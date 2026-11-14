"""
Redfin adapter — the path of least resistance (no Press-&-Hold).

Technique: drive the real (stealth) browser to redfin.com to earn cookies, then
call Redfin's OWN internal endpoints from inside the page (page.evaluate fetch),
so the requests carry the browser's TLS + fingerprint + session — which sail past
the CloudFront WAF that 403s a bare curl.

  1. location-autocomplete -> resolve region (id, type, market)
  2. gis-csv               -> structured rows (address/beds/baths/sqft/price/lat/lng/url)
  3. gis (json)            -> enrich with the primary photo (+ agent if present)

Only the fields we want: address, beds, baths, sqft, photo, price, agent, link.
"""
from __future__ import annotations

import asyncio
import csv
import io
import json

SITE = "redfin"

# Redfin's gis-csv "Download All" is hard-capped at 350 rows per query, regardless
# of num_homes. To get a complete area we split the price range into bands (each
# under the cap) and merge. MAX_FETCHES bounds total requests so that — even if a
# query ever ignored the price params — we degrade gracefully instead of fanning
# out into thousands of (rate-limit-tripping) calls.
CSV_CAP = 350
MAX_FETCHES = 24
BAND_DELAY_S = 0.9        # gentle pause between band pulls (don't burst Redfin)
MIN_BAND = 5_000          # stop splitting once a band is this narrow ($)
MAX_PRICE = 50_000_000    # top of the initial price window


async def _fetch_in_page(page, url: str) -> str:
    """Fetch a same-site URL from the page context; returns response text."""
    return await page.evaluate(
        """async (u) => { const r = await fetch(u, {credentials:'include',
            headers:{'accept':'application/json, text/plain, */*'}});
            return await r.text(); }""", url)


def _strip_prefix(txt: str) -> str:
    # Redfin JSON is guarded with "{}&&" against JSON hijacking.
    return txt[txt.index("&&") + 2:] if txt.startswith("{}&&") else txt


async def is_blocked(page) -> bool:
    try:
        txt = (await page.content()).lower()
    except Exception:  # noqa: BLE001
        return False
    return "request blocked" in txt or "access denied" in txt or "/cdn-cgi/" in txt


# Redfin gis API region_type codes, keyed by the autocomplete URL path segment.
# (The autocomplete id prefix is a DIFFERENT enum from the gis region_type, so we
# resolve type from the canonical url, e.g. /city/2287/ID/Boise -> city -> type 6.)
_URL_TYPE = {"neighborhood": "1", "zipcode": "2", "city": "6", "county": "5",
             "state": "4", "school": "8"}


async def _region(page, location: str) -> dict | None:
    url = (f"https://www.redfin.com/stingray/do/location-autocomplete"
           f"?location={location}&v=2&al=1")
    raw = _strip_prefix(await _fetch_in_page(page, url))
    try:
        data = json.loads(raw)
    except json.JSONDecodeError:
        # Non-JSON = a CloudFront/WAF block page. Surface a clear, actionable error.
        raise RuntimeError(
            "Redfin is rate-limiting this IP (returned a block page, not JSON). "
            "Wait ~15-60 min for the cooldown, then retry; keep scrapes occasional.")
    payload = data.get("payload") or {}
    cand = payload.get("exactMatch") or {}
    if not cand.get("url"):
        for s in payload.get("sections", []):
            if s.get("rows"):
                cand = s["rows"][0]
                break
    parts = (cand.get("url") or "").strip("/").split("/")  # /city/2287/ID/Boise
    if len(parts) >= 2 and parts[0] in _URL_TYPE:
        return {"region_id": parts[1], "region_type": _URL_TYPE[parts[0]],
                "market": cand.get("market"), "name": cand.get("name")}
    return None


async def og_photos(page, urls: list[str], *, limit: int = 25, concurrency: int = 2,
                    delay_ms: int = 700) -> dict:
    """
    Redfin's photo lives behind a separate media id only on the detail page, so we
    fetch each listing's og:image. GENTLE on purpose (low concurrency + per-fetch
    delay) — a fast burst gets the whole session flagged. Decoupled from the core
    scrape so a photo-block can never break listing ingestion.

    Returns {"photos": {url: photo}, "no_og": [...], "blocked": [...]} so callers can
    distinguish a genuine no-photo listing (page loaded, no og:image -> safe to mark
    'skip') from a transient WAF block / fetch error (-> retry later, never 'skip').
    """
    urls = [u for u in urls if u][:limit]
    if not urls:
        return {"photos": {}, "no_og": [], "blocked": []}
    js = """
    async ({urls, concurrency, delay}) => {
      const photos = {}, no_og = [], blocked = [];
      const re = /<meta property="og:image" content="([^"]+)"/;
      const sleep = ms => new Promise(r => setTimeout(r, ms));
      let i = 0;
      async function worker() {
        while (i < urls.length) {
          const u = urls[i++];
          try {
            const r = await fetch(u, {credentials:'include'});
            const t = await r.text(); const low = t.toLowerCase();
            if (!r.ok || low.includes('request blocked') || low.includes('access denied')
                || low.includes('/cdn-cgi/') || t.length < 500) {
              blocked.push(u);
            } else {
              const m = t.match(re);
              if (m && m[1]) photos[u] = m[1]; else no_og.push(u);
            }
          } catch(e) { blocked.push(u); }
          await sleep(delay + Math.random()*delay);
        }
      }
      await Promise.all(Array.from({length: concurrency}, worker));
      return {photos, no_og, blocked};
    }"""
    try:
        return await page.evaluate(js, {"urls": urls, "concurrency": concurrency, "delay": delay_ms})
    except Exception as exc:  # noqa: BLE001
        print(f"[redfin] og:image enrich failed (non-fatal): {exc}")
        # treat the whole batch as blocked (retry later), never as no-photo
        return {"photos": {}, "no_og": [], "blocked": urls}


async def debug_autocomplete(page, location: str) -> dict:
    """Dump the autocomplete candidates so we can pick the right region."""
    await page.goto("https://www.redfin.com/", wait_until="domcontentloaded")
    url = (f"https://www.redfin.com/stingray/do/location-autocomplete"
           f"?location={location}&v=2&al=1")
    raw = _strip_prefix(await _fetch_in_page(page, url))
    data = json.loads(raw)
    payload = data.get("payload") or {}
    out = {"exactMatch": payload.get("exactMatch"), "sections": []}
    for s in payload.get("sections", []):
        out["sections"].append({
            "name": s.get("name"),
            "rows": [{"id": r.get("id"), "name": r.get("name"), "subName": r.get("subName"),
                      "type": r.get("type"), "market": r.get("market"), "url": r.get("url")}
                     for r in (s.get("rows") or [])[:5]],
        })
    return out


async def debug_photo(page, listing_url: str) -> dict:
    """Open one listing; return og:image + any cdn-redfin photo URLs to learn the pattern."""
    if listing_url.startswith("/"):
        listing_url = "https://www.redfin.com" + listing_url
    await page.goto(listing_url, wait_until="domcontentloaded")
    og = await page.evaluate(
        """() => { const m=document.querySelector('meta[property="og:image"]');
            const imgs=[...document.querySelectorAll('img')].map(i=>i.src)
              .filter(s=>s && s.includes('cdn-redfin')).slice(0,3);
            return {og: m && m.content, imgs}; }""")
    return {"listing_url": listing_url, **og}


import re as _re

# Redfin home-detail API (no key); needs propertyId (+ listingId for full data).
_PID_RE = _re.compile(r'"propertyId"\s*:\s*(\d+)')
_LID_RE = _re.compile(r'"listingId"\s*:\s*(\d+)')


async def _fetch_detail_apis(page, listing_url: str) -> dict:
    """Land on the listing page (cookies + same origin), pull propertyId/listingId
    from the HTML, then fetch below/aboveTheFold. Returns {propertyId, listingId,
    below, above} with the parsed `payload` of each (or an error)."""
    if listing_url.startswith("/"):
        listing_url = "https://www.redfin.com" + listing_url
    if "redfin.com" not in (page.url or ""):
        await page.goto(listing_url, wait_until="domcontentloaded")
    elif page.url.rstrip("/") != listing_url.rstrip("/"):
        await page.goto(listing_url, wait_until="domcontentloaded")
    html = await page.content()
    pid = (_PID_RE.search(html) or [None, None])[1]
    lid = (_LID_RE.search(html) or [None, None])[1]
    out = {"propertyId": pid, "listingId": lid, "url": listing_url}
    if not pid:
        out["error"] = "no propertyId in page HTML"
        return out
    base = "https://www.redfin.com/stingray/api/home/details"
    qs = f"?propertyId={pid}&accessLevel=1" + (f"&listingId={lid}" if lid else "")
    for name, path in (("below", "/belowTheFold"), ("above", "/aboveTheFold")):
        try:
            raw = _strip_prefix(await _fetch_in_page(page, base + path + qs))
            out[name] = (json.loads(raw).get("payload")) or {}
        except Exception as exc:  # noqa: BLE001
            out[name] = {"_error": str(exc)[:200]}
    return out


def _extract_hoa(amenities: dict):
    """First dollar-valued Association/HOA fee in amenitiesInfo."""
    for sg in (amenities.get("superGroups") or []):
        for g in (sg.get("amenityGroups") or []):
            for e in (g.get("amenityEntries") or []):
                name = (e.get("amenityName") or "").lower()
                if "association fee" in name or "hoa" in name:
                    for v in (e.get("amenityValues") or []):
                        if "$" in str(v):
                            return str(v)
    return None


def _fmt_lot(sqft):
    if not isinstance(sqft, (int, float)) or sqft <= 0:
        return None
    return f"{sqft / 43560:.2f} acres" if sqft >= 43560 else f"{int(sqft):,} sq ft"


def _parse_facts(below: dict, above: dict) -> dict:
    """Map Redfin's below/aboveTheFold payloads to our flat fact set (verified shape)."""
    pr = below.get("publicRecordsInfo") or {}
    basic = pr.get("basicInfo") or {}
    tax = pr.get("taxInfo") or {}
    asi = above.get("addressSectionInfo") or {}
    lot_sqft = basic.get("lotSqFt")
    lot_disp = asi.get("lotSize") if isinstance(asi.get("lotSize"), str) else None
    t = asi.get("timeOnRedfin")
    facts = {
        "year_built": basic.get("yearBuilt") or asi.get("yearBuilt"),
        "lot_sqft": lot_sqft,
        "lot_size": lot_disp or _fmt_lot(lot_sqft),
        "property_type": basic.get("propertyTypeName") or asi.get("propertyType"),
        "stories": basic.get("numStories"),
        "price_per_sqft": asi.get("pricePerSqFt"),
        "hoa": _extract_hoa(below.get("amenitiesInfo") or {}),
        "tax_amount": tax.get("taxesDue"),
        "tax_year": tax.get("rollYear"),
        "assessment": tax.get("taxableLandValue"),
        "days_on_redfin": (round(t / 86_400_000) if isinstance(t, (int, float)) and t > 0
                           else asi.get("cumulativeDaysOnMarket")),
    }
    return {k: v for k, v in facts.items() if v not in (None, "")}


def _is_block_html(html: str) -> bool:
    low = (html or "").lower()
    return (not html or len(html) < 2000 or "request blocked" in low
            or "access denied" in low or "the request could not be satisfied" in low)


async def listing_details(page, urls: list[str], *, delay_ms: int = 800) -> dict:
    """For each listing URL, ONE detail-page fetch yields the og:image photo AND the
    parsed facts (year built, lot, HOA, days-on-Redfin, tax, assessment). In-page
    fetch (same-origin) + gentle pacing; a WAF block is reported, never written as data.
    Caller must land the page on redfin.com first. Returns
    {"details": {url: {photo, facts}}, "no_data": [...], "blocked": [...]}."""
    out = {"details": {}, "no_data": [], "blocked": []}
    base_api = "https://www.redfin.com/stingray/api/home/details"
    for i, u in enumerate([x for x in urls if x]):
        full = u if u.startswith("http") else "https://www.redfin.com" + u
        try:
            html = await _fetch_in_page(page, full)
        except Exception:  # noqa: BLE001
            out["blocked"].append(u)
            continue
        if _is_block_html(html):
            out["blocked"].append(u)
            continue
        m = _re.search(r'<meta property="og:image" content="([^"]+)"', html)
        photo = m.group(1) if m else None
        pid = (_PID_RE.search(html) or [None, None])[1]
        lid = (_LID_RE.search(html) or [None, None])[1]
        facts = {}
        if pid:
            qs = f"?propertyId={pid}&accessLevel=1" + (f"&listingId={lid}" if lid else "")
            below = above = {}
            try:
                below = (json.loads(_strip_prefix(await _fetch_in_page(page, base_api + "/belowTheFold" + qs))).get("payload")) or {}
            except Exception:  # noqa: BLE001
                pass
            try:
                above = (json.loads(_strip_prefix(await _fetch_in_page(page, base_api + "/aboveTheFold" + qs))).get("payload")) or {}
            except Exception:  # noqa: BLE001
                pass
            facts = _parse_facts(below, above)
        out["details"][u] = {"photo": photo, "facts": facts}
        if not photo and not facts:
            out["no_data"].append(u)
        await asyncio.sleep(delay_ms / 1000)
    return out


async def debug_detail(page, listing_url: str) -> dict:
    """Dump the structure of the home-detail API so we can map fact paths."""
    d = await _fetch_detail_apis(page, listing_url)
    below, above = d.get("below") or {}, d.get("above") or {}
    pr = (below.get("publicRecordsInfo") or {}) if isinstance(below, dict) else {}
    return {
        "propertyId": d.get("propertyId"), "listingId": d.get("listingId"),
        "below_keys": sorted(below.keys()) if isinstance(below, dict) else below,
        "above_keys": sorted(above.keys()) if isinstance(above, dict) else above,
        "publicRecordsInfo_keys": sorted(pr.keys()),
        "basicInfo": pr.get("basicInfo"),
        "taxInfo_sample": (pr.get("taxInfo") or {}),
        "allTaxInfo_head": (pr.get("allTaxInfo") or [])[:3],
        "mortgageCalculatorInfo_keys": sorted((below.get("mortgageCalculatorInfo") or {}).keys()) if isinstance(below.get("mortgageCalculatorInfo"), dict) else None,
        "propertyHistory_head": ((below.get("propertyHistoryInfo") or {}).get("events") or [])[:2],
        "addressSectionInfo": above.get("addressSectionInfo") if isinstance(above, dict) else None,
        "amenities_superGroup_titles": [g.get("titleString") or g.get("groupTitle")
            for g in ((below.get("amenitiesInfo") or {}).get("superGroups") or [])] if isinstance(below.get("amenitiesInfo"), dict) else None,
        "amenities_hoa_search": _hoa_probe(below.get("amenitiesInfo") or {}),
    }


def _hoa_probe(amenities: dict) -> list:
    """Walk amenitiesInfo for any HOA/association fee strings."""
    hits = []
    for sg in (amenities.get("superGroups") or []):
        for g in (sg.get("amenityGroups") or []):
            for e in (g.get("amenityEntries") or []):
                name = (e.get("amenityName") or "")
                vals = e.get("amenityValues") or []
                if any(k in name.lower() for k in ("hoa", "association", "assoc")):
                    hits.append({"name": name, "values": vals})
    return hits[:8]


async def debug_gis(page, location: str) -> dict:
    """Inspect the raw gis JSON so we can map the photo/agent fields correctly."""
    await page.goto("https://www.redfin.com/", wait_until="domcontentloaded")
    region = await _region(page, location)
    if not region:
        return {"error": "no region", "raw_region": region}
    url = (f"https://www.redfin.com/stingray/api/gis?al=1"
           f"&region_id={region['region_id']}&region_type={region['region_type']}"
           f"&num_homes=5&status=9&uipt=1,2,3,4,5,6&v=8&market={region.get('market') or ''}")
    raw = await _fetch_in_page(page, url)
    try:
        data = json.loads(_strip_prefix(raw))
        homes = ((data.get("payload") or {}).get("homes")) or []
        summ = [{"status": h.get("mlsStatus"), "propertyId": h.get("propertyId"),
                 "listingId": h.get("listingId"), "url": h.get("url"),
                 "photos": h.get("photos"), "photoFormat": h.get("photoFormat")}
                for h in homes[:12]]
        return {"region": region, "n_homes": len(homes), "homes": summ}
    except Exception as exc:  # noqa: BLE001
        return {"region": region, "error": str(exc), "raw_head": raw[:500]}


def _csv_url(region: dict, lo: int | None = None, hi: int | None = None) -> str:
    url = (f"https://www.redfin.com/stingray/api/gis-csv?al=1"
           f"&region_id={region['region_id']}&region_type={region['region_type']}"
           f"&num_homes={CSV_CAP}&status=9&uipt=1,2,3,4,5,6&v=8"
           f"&market={region.get('market') or ''}")
    if lo is not None:
        url += f"&min_price={lo}"
    if hi is not None:
        url += f"&max_price={hi}"
    return url


async def _fetch_csv_rows(page, region: dict, lo: int | None, hi: int | None) -> list[dict]:
    text = await _fetch_in_page(page, _csv_url(region, lo, hi))
    if "request blocked" in text.lower() or text.strip().startswith("<"):
        raise RuntimeError("redfin gis-csv blocked")
    return list(csv.DictReader(io.StringIO(text)))


async def _pull_region(page, region: dict) -> list[dict]:
    """Pull every for-sale row for a region, splitting price bands around the
    350-row gis-csv cap so large areas aren't silently truncated. Deduped by URL."""
    seen: dict[str, dict] = {}
    fetches = 0
    capped_bands = 0

    async def band(lo: int, hi: int, depth: int) -> None:
        nonlocal fetches, capped_bands
        if fetches >= MAX_FETCHES:
            return
        fetches += 1
        rows = await _fetch_csv_rows(page, region, lo, hi if hi < MAX_PRICE else None)
        if fetches > 1:
            await asyncio.sleep(BAND_DELAY_S)
        if len(rows) >= CSV_CAP and (hi - lo) > MIN_BAND and fetches < MAX_FETCHES:
            capped_bands += 1
            mid = (lo + hi) // 2
            await band(lo, mid, depth + 1)
            await band(mid + 1, hi, depth + 1)
        else:
            for r in rows:
                url = next((v for k, v in r.items() if k.startswith("URL")), None)
                seen[url or repr(sorted(r.items()))] = r

    await band(0, MAX_PRICE, 0)
    print(f"[redfin] region {region.get('name')}: {len(seen)} unique rows "
          f"({fetches} band fetches, {capped_bands} splits)")
    return list(seen.values())


async def scrape(page, location: str, max_pages: int = 1, with_photos: bool = True) -> list[dict]:
    await page.goto("https://www.redfin.com/", wait_until="domcontentloaded")
    region = await _region(page, location)
    if not region:
        raise RuntimeError(f"could not resolve Redfin region for {location!r}")

    rows = await _pull_region(page, region)
    out = []
    for r in rows:
        url = next((v for k, v in r.items() if k.startswith("URL")), None)
        if url and url.startswith("/"):
            url = "https://www.redfin.com" + url
        lid = (url or "").rstrip("/").split("/")[-1]
        addr = ", ".join(x for x in [r.get("ADDRESS"), r.get("CITY"),
                                     r.get("STATE OR PROVINCE"), r.get("ZIP OR POSTAL CODE")] if x)

        def _i(k):
            try:
                return int(float(r[k]))
            except (KeyError, ValueError, TypeError):
                return None

        def _f(k):
            try:
                return float(r[k])
            except (KeyError, ValueError, TypeError):
                return None

        out.append({
            "id": f"redfin:{lid}", "source_site": "redfin", "address": addr or None,
            "lat": _f("LATITUDE"), "lng": _f("LONGITUDE"),
            "price": _i("PRICE"), "beds": _i("BEDS"), "baths": _f("BATHS"),
            "sqft": _i("SQUARE FEET"), "status": r.get("STATUS") or "active",
            "url": url, "thumbnail_url": None, "agent": None,
        })

    # Core listing data (above) is now complete and safe. Photo enrichment is a
    # SEPARATE, gentle, best-effort pass — decoupled so it can never break core.
    if with_photos:
        res = await og_photos(page, [h["url"] for h in out])
        pmap = res.get("photos", {})
        for h in out:
            h["thumbnail_url"] = pmap.get(h["url"])
    return out
