"""
Server-side scrape scheduler. A single background worker drains `scrape_queue`
gently — one job every TICK seconds — so scraping runs all night with no Claude
involvement and a low per-source request rate (avoids IP bans). Jobs can recur
(refresh) until they expire.

Job kinds:
  realestate       -> scraper /scrape (redfin, core fields, NO photos) for a city
  photo_enrich     -> scraper /enrich_photos for listings missing a photo (priority
                      queue: route / GPS-near jobs get low `priority` = run first)
  campgrounds_osm  -> OpenStreetMap Overpass campgrounds for a bbox (incl. private)
  campgrounds_rec  -> recreation.gov facility discovery for a query/state
  events           -> scraper /scrape_events for a city (JSON-LD aggregators)
"""
from __future__ import annotations

import asyncio
import json
import time

import httpx

from . import db
from .config import settings
from .services import news as news_svc
from .services import overpass, recreation
from .services import research as research_svc

TICK = 45  # seconds between jobs (gentle pacing)
_BLOCK_BACKOFF = 1800  # 30 min if a source rate-limits us (doubles per repeat block)
_ERR_BACKOFF = 300     # 5 min after an ordinary error (doubles per repeat failure)
_MAX_BLOCK_BACKOFF = 6 * 3600
_MAX_ERR_BACKOFF = 2 * 3600
_STALE_RUNNING_S = 2 * 3600   # a 'running' row this old with no live task is an orphan

# Lane-wide cooldown after a block. A rate-limit is per *site*, not per job: without
# this, each of the ~10 Redfin cities took its turn hitting the block page every few
# minutes, which kept the IP banned indefinitely (Oct 2026: 29k failed scrapes).
_lane_cooldown: dict[str, float] = {}   # lane -> monotonic time it may run again
_lane_blocks: dict[str, int] = {}       # lane -> consecutive blocks (escalates cooldown)


class ScraperError(RuntimeError):
    """Scraper returned an HTTP error; the message carries its `detail` so block
    detection sees "rate-limiting"/"CAPTCHA" rather than a bare "502 Bad Gateway"."""
    def __init__(self, msg: str, status: int):
        super().__init__(msg)
        self.status = status


def _note_block(lane: str) -> int:
    """Pause every job in `lane` — the site is rate-limiting us. Escalates on repeats."""
    n = _lane_blocks[lane] = _lane_blocks.get(lane, 0) + 1
    cool = min(_MAX_BLOCK_BACKOFF, _BLOCK_BACKOFF * 2 ** (n - 1))
    _lane_cooldown[lane] = time.monotonic() + cool
    print(f"[scheduler] lane {lane} blocked ({n}x in a row) — pausing the whole lane {cool // 60} min")
    return cool


async def enqueue(conn, kind, *, location=None, params=None, priority=100,
                  recur_seconds=None, expires_at=None, not_before_s=0):
    await conn.execute(
        """INSERT INTO scrape_queue (kind, location, params, priority, recur_seconds,
               expires_at, not_before)
           VALUES ($1,$2,$3::jsonb,$4,$5,$6, now() + ($7 || ' seconds')::interval)""",
        kind, location, json.dumps(params or {}), priority, recur_seconds,
        expires_at, str(not_before_s))


# ───────────────────────── handlers ─────────────────────────

async def _scraper_post(path: str, body: dict, timeout=420.0) -> dict:
    # Retry once on a transient failure (e.g. a cold-browser 502 on the first call
    # after idle) before giving up to the queue's backoff — but never retry a block:
    # hitting a site again straight after it rate-limited us only extends the ban.
    last = None
    for attempt in range(2):
        try:
            async with httpx.AsyncClient(timeout=timeout) as c:
                r = await c.post(f"{settings.scraper_base_url}{path}", json=body)
            if r.status_code >= 400:
                try:
                    detail = r.json().get("detail")
                except Exception:  # noqa: BLE001
                    detail = r.text[:300]
                raise ScraperError(f"scraper {path} {r.status_code}: {detail or r.reason_phrase}", r.status_code)
            return r.json()
        except Exception as exc:  # noqa: BLE001
            last = exc
            if _is_block(str(exc)) or (isinstance(exc, ScraperError) and exc.status < 500):
                break
            if attempt == 0:
                await asyncio.sleep(8)
    raise last


async def _h_realestate(conn, job) -> dict:
    p = job["params"]
    out = await _scraper_post("/scrape", {
        "site": p.get("site", "redfin"), "location": job["location"],
        "max_pages": p.get("max_pages", 1), "with_photos": False})
    # queue a bulk photo-enrich for this area's pending listings (delayed) — the
    # backlog then self-paces at ~30 photos / 5 min.
    await enqueue(conn, "photo_enrich", location=job["location"],
                  params={"limit": 30}, priority=500, not_before_s=300)
    await _ensure_detail_backfill(conn)   # keep facts backfilling after new listings land
    return out


async def _h_photo_enrich(conn, job) -> dict:
    p = job["params"]
    ids = p.get("ids")
    if ids:
        rows = await conn.fetch(
            "SELECT id, details->>'listing_url' AS url FROM listings WHERE id = ANY($1::text[])", ids)
    elif p.get("bbox"):
        s, w, n, e = p["bbox"]
        rows = await conn.fetch(
            """SELECT id, details->>'listing_url' AS url FROM listings
               WHERE photo_state='pending' AND source_site='redfin'
                 AND ST_Y(geom::geometry) BETWEEN $1 AND $3
                 AND ST_X(geom::geometry) BETWEEN $2 AND $4
               LIMIT $5""", s, w, n, e, p.get("limit", 25))
    else:
        rows = await conn.fetch(
            """SELECT id, details->>'listing_url' AS url FROM listings
               WHERE photo_state='pending' AND source_site='redfin'
                 AND details->>'listing_url' IS NOT NULL
               ORDER BY last_seen DESC LIMIT $1""", p.get("limit", 25))
    listings = [{"id": r["id"], "url": r["url"]} for r in rows if r["url"]]
    if not listings:
        return {"enriched": 0, "pending": 0}
    res = await _scraper_post("/enrich_photos", {"listings": listings})
    photos = res.get("photos", {})
    no_photo = set(res.get("no_photo", []))   # page loaded, genuinely no og:image
    blocked = set(res.get("blocked", []))     # WAF block / fetch error -> retry, don't skip
    enriched = 0
    for r in rows:
        photo = photos.get(r["id"])
        if photo:
            await conn.execute(
                "UPDATE listings SET thumbnail_url=$2, photo_state='done' WHERE id=$1",
                r["id"], photo)
            enriched += 1
        elif r["id"] in no_photo:
            # only mark skip when Redfin genuinely has no photo for this listing
            await conn.execute(
                "UPDATE listings SET photo_state='skip' WHERE id=$1 AND photo_state='pending'",
                r["id"])
        # blocked / unknown -> leave 'pending' so it retries on a later pass
    remaining = await conn.fetchval(
        "SELECT count(*) FROM listings WHERE photo_state='pending' AND source_site='redfin'")
    # keep draining the bulk backlog GENTLY; if this batch was mostly blocked, back
    # off hard (30 min) so we don't keep hammering Redfin during an IP cooldown.
    mostly_blocked = len(blocked) > max(1, len(listings) // 2)
    if remaining and not ids:
        delay = 1800 if mostly_blocked else 300
        await enqueue(conn, "photo_enrich", params={"limit": 30}, priority=600, not_before_s=delay)
    if mostly_blocked:            # pause the whole Redfin lane, not just this job
        _note_block("redfin")
    return {"lane_blocked": mostly_blocked, "enriched": enriched, "no_photo": len(no_photo), "blocked": len(blocked),
            "remaining_pending": remaining}


async def _store_detail(conn, listing_id: str, facts: dict, photo, state: str) -> None:
    """Merge Redfin facts into listings.details (keeping listing_url/agent) and fill
    the thumbnail if we don't have one yet.

    Also stamps facts.list_date = local today − days_on_redfin at capture. DOM is a
    one-time snapshot that never updates, so deriving the list date later as
    CURRENT_DATE − DOM drifts every listing a day forward per day — which stacked
    thousands of them onto the dashboard trend's last day."""
    await conn.execute(
        """UPDATE listings SET
             details = COALESCE(details,'{}'::jsonb)
                       || jsonb_build_object('facts',
                            CASE WHEN ($2::jsonb->>'days_on_redfin') ~ '^[0-9]+$'
                                  AND NOT ($2::jsonb ? 'list_date')
                                 THEN $2::jsonb || jsonb_build_object('list_date',
                                        ((now() AT TIME ZONE $5)::date
                                          - ($2::jsonb->>'days_on_redfin')::int)::text)
                                 ELSE $2::jsonb END,
                          'facts_state', $3::text),
             thumbnail_url = COALESCE(thumbnail_url, $4::text),
             photo_state = CASE WHEN thumbnail_url IS NULL AND $4::text IS NOT NULL
                                THEN 'done' ELSE photo_state END
           WHERE id=$1""",
        listing_id, json.dumps(facts or {}), state, photo, settings.local_tz)


async def _ensure_detail_backfill(conn) -> None:
    """Seed a single facts-backfill chain if one isn't already queued/running."""
    cnt = await conn.fetchval(
        "SELECT count(*) FROM scrape_queue WHERE kind='detail_enrich' AND status IN ('queued','running')")
    if not cnt:
        await enqueue(conn, "detail_enrich", params={"limit": 15}, priority=650, not_before_s=120)


import math as _math

def _bbox_for(lat: float, lng: float, radius_mi: float) -> list:
    """(south, west, north, east) box around a point — matches overpass.ingest order."""
    d = radius_mi / 69.0
    dl = radius_mi / (69.0 * max(0.2, _math.cos(_math.radians(lat))))
    return [lat - d, lng - dl, lat + d, lng + dl]


# Per-location source → recurring job spec. recur in seconds.
_LISTINGS_RECUR = 86400
_EVENTS_RECUR = 86400
_CAMP_RECUR = 604800
_NEWS_RECUR = 86400        # daily news scan across all locations
_RESEARCH_RECUR = 10800    # research watch every 3h (cheap: DB diff + news match)
_GALLERY_RECUR = 1800      # gallery backfill every 30 min (few pages, Redfin lane)
_PRUNE_RECUR = 86400       # queue-history prune, daily
_QUEUE_RETAIN_DAYS = 14    # keep this much finished history for the Queue tab


async def ensure_singletons(conn) -> dict:
    """Ensure the always-on recurring jobs exist exactly once (news scan, research
    watch). Unlike sync_locations these are app-wide, not per-location, and run via
    the in-process drain regardless of the orchestrator flag."""
    spec = {"news_scan": _NEWS_RECUR, "research_watch": _RESEARCH_RECUR,
            "gallery_enrich": _GALLERY_RECUR, "queue_prune": _PRUNE_RECUR}
    added = 0
    for kind, recur in spec.items():
        exists = await conn.fetchval(
            "SELECT 1 FROM scrape_queue WHERE kind=$1 AND status IN ('queued','running') LIMIT 1", kind)
        if not exists:
            await enqueue(conn, kind, priority=120, recur_seconds=recur, not_before_s=60)
            added += 1
    return {"singletons_added": added}


async def sync_locations(conn) -> dict:
    """Reconcile recurring scrape_queue jobs (tagged params.location_id) against the
    `locations` table. Adds jobs for enabled location×source, drops jobs whose
    location/source is gone or disabled. Geocodes a location if lat/lng is missing."""
    try:
        locs = await conn.fetch("SELECT * FROM locations")
    except Exception:  # table not migrated yet
        return {"synced": 0, "skipped": "no locations table"}
    # geocode any location missing coords (needed for campgrounds bbox)
    from .geocode import geocode
    for loc in locs:
        if loc["enabled"] and (loc["lat"] is None or loc["lng"] is None) and loc["label"]:
            coords = await geocode(loc["label"])
            if coords:
                await conn.execute("UPDATE locations SET lat=$2, lng=$3 WHERE id=$1",
                                   loc["id"], coords[0], coords[1])
    locs = await conn.fetch("SELECT * FROM locations")

    # desired set of (location_id, kind, jobspec)
    desired = {}  # (loc_id, kind) -> dict(location, params, recur)
    for loc in locs:
        if not loc["enabled"]:
            continue
        srcs = loc["sources"] if isinstance(loc["sources"], list) else json.loads(loc["sources"] or "[]")
        lid, label, lat, lng, rad = loc["id"], loc["label"], loc["lat"], loc["lng"], loc["radius_mi"]
        if "listings" in srcs:
            desired[(lid, "realestate")] = dict(
                location=label, recur=_LISTINGS_RECUR,
                params={"site": "redfin", "location_id": lid})
        if "events" in srcs:
            desired[(lid, "events")] = dict(
                location=label, recur=_EVENTS_RECUR,
                params={"location_id": lid, "lat": lat, "lng": lng, "radius_mi": rad})
        if "campgrounds" in srcs:
            desired[(lid, "campgrounds_rec")] = dict(
                location=label, recur=_CAMP_RECUR, params={"location_id": lid})
            if lat is not None and lng is not None:
                desired[(lid, "campgrounds_osm")] = dict(
                    location=label, recur=_CAMP_RECUR,
                    params={"location_id": lid, "bbox": _bbox_for(lat, lng, rad or 25)})

    existing = await conn.fetch(
        """SELECT id, kind, status, params FROM scrape_queue
           WHERE status IN ('queued','running') AND params ? 'location_id'""")
    have = {}
    for row in existing:
        p = row["params"] if isinstance(row["params"], dict) else json.loads(row["params"] or "{}")
        have.setdefault((p.get("location_id"), row["kind"]), []).append(row)

    added = removed = 0
    for key, spec in desired.items():
        if key not in have:
            await enqueue(conn, key[1], location=spec["location"], params=spec["params"],
                          priority=90, recur_seconds=spec["recur"],
                          not_before_s=10 + (added % 12) * 30)  # light stagger
            added += 1
    for key, rows in have.items():
        if key not in desired:
            for row in rows:
                if row["status"] == "running":
                    await conn.execute("UPDATE scrape_queue SET recur_seconds=NULL WHERE id=$1", row["id"])
                else:
                    await conn.execute("DELETE FROM scrape_queue WHERE id=$1", row["id"])
                removed += 1
    return {"locations": len(locs), "jobs_added": added, "jobs_removed": removed}


async def _h_detail_enrich(conn, job) -> dict:
    """Backfill year-built/lot/HOA/days-on-Redfin/tax/assessment (+ photo if missing)
    via one detail-page fetch per listing. Gentle (~15 / 5 min), block-aware."""
    p = job["params"]
    ids = p.get("ids")
    if ids:
        rows = await conn.fetch(
            "SELECT id, details->>'listing_url' AS url FROM listings WHERE id = ANY($1::text[])", ids)
    else:
        rows = await conn.fetch(
            """SELECT id, details->>'listing_url' AS url FROM listings
               WHERE source_site='redfin' AND (details->'facts') IS NULL
                 AND details->>'listing_url' IS NOT NULL
               ORDER BY last_seen DESC LIMIT $1""", p.get("limit", 15))
    listings = [{"id": r["id"], "url": r["url"]} for r in rows if r["url"]]
    if not listings:
        return {"enriched": 0, "remaining": 0}
    res = await _scraper_post("/enrich_details", {"listings": listings})
    details = res.get("details", {})
    nodata = set(res.get("no_data", []))
    blocked = set(res.get("blocked", []))
    enriched = 0
    for r in rows:
        d = details.get(r["id"])
        if d is None:
            continue  # blocked / not returned -> leave for a later pass (no facts key)
        facts = d.get("facts") or {}
        state = "nodata" if (not facts and r["id"] in nodata) else "done"
        await _store_detail(conn, r["id"], facts, d.get("photo"), state)
        enriched += 1
    remaining = await conn.fetchval(
        """SELECT count(*) FROM listings WHERE source_site='redfin'
             AND (details->'facts') IS NULL AND details->>'listing_url' IS NOT NULL""")
    mostly_blocked = len(blocked) > max(1, len(listings) // 2)
    if remaining and not ids:
        delay = 1800 if mostly_blocked else 300
        await enqueue(conn, "detail_enrich", params={"limit": 15}, priority=650, not_before_s=delay)
    if mostly_blocked:            # pause the whole Redfin lane, not just this job
        _note_block("redfin")
    return {"lane_blocked": mostly_blocked, "enriched": enriched, "blocked": len(blocked), "remaining": remaining}


async def _h_campgrounds_osm(conn, job) -> dict:
    return await overpass.ingest(conn, tuple(job["params"]["bbox"]))


async def _h_campgrounds_rec(conn, job) -> dict:
    return await recreation.discover(conn, job["location"], limit=job["params"].get("limit", 50))


async def _h_campground_poll(conn, job) -> dict:
    """Poll all enabled campground watches → snapshot → diff → notify on openings."""
    return await recreation.run_poll(conn, notify=True)


async def _h_geocode_campgrounds(conn, job) -> dict:
    """Backfill city/state on campgrounds via reverse geocoding (gentle, recurring).

    Every attempt stamps meta.geo_checked, and selection skips stamped rows. Without
    that this loops forever: rural/foreign campgrounds reverse-geocode to a state but
    no city, the old code wrote {"city": null}, and `meta->>'city' IS NULL` is TRUE for
    a JSON null — so the same rows were re-fetched every 30s indefinitely (that ran
    from June to September and produced ~89k queue rows + constant Nominatim 429s).
    """
    from .geocode import reverse
    _PENDING = """geom IS NOT NULL
                  AND (meta->>'city') IS NULL AND (meta->>'addr:city') IS NULL
                  AND NOT (meta ? 'geo_checked')"""
    rows = await conn.fetch(
        f"""SELECT id, meta, ST_Y(geom::geometry) AS lat, ST_X(geom::geometry) AS lng
            FROM campgrounds WHERE {_PENDING} LIMIT $1""",
        job["params"].get("limit", 15))
    done = missed = answered = 0
    for r in rows:
        city, state = await reverse(r["lat"], r["lng"])
        if city or state:
            answered += 1               # the API responded with *something* → not throttled
        meta = r["meta"]
        meta = json.loads(meta) if isinstance(meta, str) else (meta or {})
        meta["geo_checked"] = True          # attempted — never re-queue this row
        if city:
            meta["city"] = city
            done += 1
        else:
            missed += 1                     # no city for this point (rural/foreign)
        if state:
            meta["state"] = state
        await conn.execute("UPDATE campgrounds SET meta=$2::jsonb WHERE id=$1",
                           r["id"], json.dumps(meta))
    remaining = await conn.fetchval(f"SELECT count(*) FROM campgrounds WHERE {_PENDING}")
    # Keep draining gently. Back off hard ONLY when nothing answered at all — that is
    # the rate-limit signature. A pass of genuine rural "state but no city" misses is a
    # real result, so it must not slow the drain (that would stretch it to ~35h).
    if remaining and rows:
        await enqueue(conn, "geocode_campgrounds", params={"limit": 15}, priority=700,
                      not_before_s=60 if answered else 600)
    return {"geocoded": done, "no_city": missed, "answered": answered, "remaining": remaining}


async def _h_events(conn, job) -> dict:
    p = job.get("params") or {}
    res = await _scraper_post("/scrape_events", {
        "location": job["location"], "lat": p.get("lat"), "lng": p.get("lng"),
        "radius_mi": p.get("radius_mi")})
    events = res.get("events", [])
    from .geocode import geocode
    new = 0
    for ev in events:
        try:
            new += await _ingest_event(conn, ev, job["location"], geocode)
        except Exception as exc:  # noqa: BLE001
            print(f"[events] skip {ev.get('id')}: {exc}")
    return {"fetched": len(events), "new": new}


def _parse_dt(s):
    """Lenient ISO parse (date-only, 'Z', offsets) -> datetime or None."""
    if not s or not isinstance(s, str):
        return None
    import datetime as _dt
    s = s.strip()
    try:
        if len(s) == 10:  # YYYY-MM-DD
            return _dt.datetime.fromisoformat(s)
        return _dt.datetime.fromisoformat(s.replace("Z", "+00:00"))
    except ValueError:
        return None


async def _ingest_event(conn, ev, area, geocode) -> int:
    lat, lng = ev.get("lat"), ev.get("lng")
    if lat is None or lng is None:
        # Prefer the event's REAL address (so e.g. Ford Amphitheater pins to Nampa,
        # not the Boise metro). Order: street address → venue+address → venue as a POI
        # in the metro → bare address. "venue, <metro>" is the last resort.
        addr = (ev.get("meta") or {}).get("address")
        venue = ev.get("venue")
        cands = []
        if addr and any(ch.isdigit() for ch in addr): cands.append(addr)   # has a street number
        if venue and addr: cands.append(f"{venue}, {addr}")
        if venue: cands.append(f"{venue}, {area}")
        if addr: cands.append(addr)
        for cand in cands:
            coords = await geocode(cand)
            if coords:
                lat, lng = coords
                break
    existed = await conn.fetchval("SELECT 1 FROM events WHERE id=$1", ev["id"])
    await conn.execute(
            """INSERT INTO events (id, source, title, category, geom, starts_at, ends_at,
                   venue, url, area, image, meta)
               VALUES ($1,$2,$3,$4,
                   CASE WHEN $5::float8 IS NULL THEN NULL ELSE ST_MakePoint($6,$5)::geography END,
                   $7, $8, $9,$10,$11,$12,$13::jsonb)
               ON CONFLICT (id) DO UPDATE SET title=EXCLUDED.title,
                   starts_at=EXCLUDED.starts_at, venue=EXCLUDED.venue,
                   geom=COALESCE(EXCLUDED.geom, events.geom),
                   image=COALESCE(EXCLUDED.image, events.image)""",
        ev["id"], ev.get("source", "scrape"), ev.get("title"), ev.get("category"),
        lat, lng, _parse_dt(ev.get("starts_at")), _parse_dt(ev.get("ends_at")),
        ev.get("venue"), ev.get("url"), area, ev.get("image"), json.dumps(ev.get("meta", {})))
    return 0 if existed else 1


async def _h_campgrounds_captcha(conn, job) -> dict:
    """CAPTCHA-gated state-park scrape (Idaho/ReserveAmerica). Only reaches here AFTER a
    human approves the job (see the gate in _claim_due) — never runs unattended."""
    res = await _scraper_post("/scrape_campgrounds_captcha", {"location": job["location"]}, timeout=420.0)
    cgs = res.get("campgrounds", []) or []
    new = 0
    for c in cgs:
        if c.get("lat") is None or c.get("lng") is None or not c.get("id"):
            continue
        existed = await conn.fetchval("SELECT 1 FROM campgrounds WHERE id=$1", c["id"])
        await conn.execute(
            """INSERT INTO campgrounds (id, provider, name, geom, meta)
               VALUES ($1,'idaho',$2, ST_MakePoint($3,$4)::geography, $5::jsonb)
               ON CONFLICT (id) DO UPDATE SET name=EXCLUDED.name, geom=EXCLUDED.geom""",
            c["id"], c.get("name") or "", c["lng"], c["lat"], json.dumps(c.get("meta") or {}))
        if not existed:
            new += 1
    return {"fetched": len(cgs), "new": new, "note": res.get("note") or res.get("error")}


async def _h_gallery_enrich(conn, job) -> dict:
    """Slowly backfill full photo galleries (details.photos) for active listings —
    the Window Shop swiper's on-tap fetch is the priority path and caches the same
    way; this keeps the swipe instant for listings you haven't tapped yet. Gentle:
    a few Redfin pages per pass, sharing the redfin lane's pacing/backoff."""
    from .routers.meta import is_listing_photo
    limit = int(job["params"].get("limit", 8))
    # NB: sources disagree on status casing ("Active" vs "active") — normalise.
    rows = await conn.fetch(
        """SELECT id, details->>'listing_url' AS url FROM listings
           WHERE lower(replace(COALESCE(status,''),' ','_')) NOT IN ('off_market','sold')
             AND details ? 'listing_url'
             AND NOT details ? 'photos' AND NOT details ? 'photos_miss'
           ORDER BY last_seen DESC LIMIT $1""", limit)
    done = misses = 0
    for r in rows:
        out = await _scraper_post("/fetch_extract", {
            "url": r["url"], "wait_ms": 1200, "row_selector": "img", "limit": 200,
            "fields": [{"key": "src", "kind": "attr", "attr": "src"},
                       {"key": "dsrc", "kind": "attr", "attr": "data-src"}]}, timeout=120)
        photos, seen = [], set()
        for row in out.get("rows", []):
            for u in (row.get("src"), row.get("dsrc")):
                if u and is_listing_photo(u) and u not in seen:
                    seen.add(u)
                    photos.append(u)
        if photos:
            await conn.execute(
                "UPDATE listings SET details = details || jsonb_build_object('photos', $2::jsonb) WHERE id=$1",
                r["id"], json.dumps(photos[:40]))
            done += 1
        else:   # page loaded but no gallery found — mark so we don't hammer it (on-tap still retries live)
            await conn.execute(
                "UPDATE listings SET details = details || '{\"photos_miss\": true}'::jsonb WHERE id=$1", r["id"])
            misses += 1
    remaining = await conn.fetchval(
        """SELECT count(*) FROM listings
           WHERE lower(replace(COALESCE(status,''),' ','_')) NOT IN ('off_market','sold')
             AND details ? 'listing_url'
             AND NOT details ? 'photos' AND NOT details ? 'photos_miss'""")
    return {"galleries": done, "misses": misses, "remaining": remaining}


async def _h_queue_prune(conn, job) -> dict:
    """Trim finished queue history so the table (and the Queue tab's sort) stays small.

    Deliberately narrow: only rows that are BOTH status='done' AND non-recurring.
    Recurring rows are the live schedule — deleting one silently stops that pipeline
    forever, so they are excluded even though a recurring row is never 'done'."""
    days = int(job["params"].get("retain_days", _QUEUE_RETAIN_DAYS))
    res = await conn.execute(
        """DELETE FROM scrape_queue
           WHERE status = 'done' AND recur_seconds IS NULL
             AND updated_at < now() - ($1 || ' days')::interval""", str(days))
    pruned = int(res.rsplit(" ", 1)[-1]) if res.startswith("DELETE") else 0
    remaining = await conn.fetchval("SELECT count(*) FROM scrape_queue")
    return {"pruned": pruned, "retain_days": days, "remaining": remaining}


async def _h_news_scan(conn, job) -> dict:
    """Pull Google News RSS for every enabled location into news_items, then run the
    research watch so news matching a tracked item fires its notification."""
    out = await news_svc.run_scan(conn)
    if out.get("new"):
        try:
            out["research"] = await research_svc.run_watch(conn)
        except Exception as exc:  # noqa: BLE001
            out["research_error"] = str(exc)[:200]
    return out


async def _h_research_watch(conn, job) -> dict:
    """Diff linked listings (price/status/delisted), find new nearby listings, and
    match fresh news — emitting research_events + notifications."""
    return await research_svc.run_watch(conn)


HANDLERS = {
    "realestate": _h_realestate,
    "photo_enrich": _h_photo_enrich,
    "detail_enrich": _h_detail_enrich,
    "campgrounds_osm": _h_campgrounds_osm,
    "campgrounds_rec": _h_campgrounds_rec,
    "campground_poll": _h_campground_poll,
    "geocode_campgrounds": _h_geocode_campgrounds,
    "campgrounds_captcha": _h_campgrounds_captcha,
    "events": _h_events,
    "news_scan": _h_news_scan,
    "research_watch": _h_research_watch,
    "gallery_enrich": _h_gallery_enrich,
    "queue_prune": _h_queue_prune,
}


# ───────────────────────── worker loop ─────────────────────────

def _is_block(err: str) -> bool:
    e = err.lower()
    return "rate-limit" in e or "429" in e or "block" in e or "captcha" in e


# Rate-limit "lanes": jobs in the same lane hit the same site, so at most one runs
# at a time (paced by TICK); different lanes run CONCURRENTLY — a Redfin pull, a
# campground/rec.gov pull and an events pull can all be in flight together. (The
# scraper's single browser still serialises browser-based jobs internally, so this
# never raises the per-site request rate.)
LANE = {
    "realestate": "redfin", "photo_enrich": "redfin", "detail_enrich": "redfin",
    "campgrounds_osm": "camp", "campgrounds_rec": "camp",
    "campground_poll": "camp", "geocode_campgrounds": "camp",
    "campgrounds_captcha": "captcha",   # own lane; human-approval-gated (see _claim_due)
    "events": "events",
    "news_scan": "news", "research_watch": "research",   # HTTP/DB only — own light lanes
    "queue_prune": "maint",     # DB-only bookkeeping — never blocks a scrape lane
    "gallery_enrich": "redfin",   # hits Redfin pages — must share the redfin lane's pacing
}
def _lane(kind: str) -> str:
    return LANE.get(kind, kind)


async def _claim_due(busy_lanes: set) -> dict | None:
    """Claim the highest-priority due job whose lane is free; mark it running."""
    async with db.pool().acquire() as conn:
        rows = await conn.fetch(
            """SELECT * FROM scrape_queue WHERE status='queued' AND not_before <= now()
               ORDER BY priority, not_before LIMIT 40""")
        for row in rows:
            if _lane(row["kind"]) in busy_lanes:
                continue
            params = row["params"] if isinstance(row["params"], dict) else json.loads(row["params"] or "{}")
            # APPROVAL GATE: a CAPTCHA job must be human-approved before it runs. On first
            # sight, park it in needs_approval + notify; never auto-run unattended.
            if row["kind"] == "campgrounds_captcha" and not params.get("approved"):
                await conn.execute(
                    "UPDATE scrape_queue SET status='needs_approval', updated_at=now() WHERE id=$1", row["id"])
                try:
                    from .notifications import notify
                    await notify("captcha_approval", "CAPTCHA scrape ready",
                                 f"A CAPTCHA campground scrape ({row['location'] or 'Idaho'}) is ready — approve to start.",
                                 data={"link": "tab=queue", "job_id": row["id"]})
                except Exception as exc:  # noqa: BLE001
                    print(f"[scheduler] approval notify failed: {exc}")
                continue
            await conn.execute(
                "UPDATE scrape_queue SET status='running', updated_at=now() WHERE id=$1", row["id"])
            job = dict(row)
            job["params"] = params
            return job
    return None


async def _run_job(job: dict) -> None:
    """Run one already-claimed job: invoke its handler, store result / recur / backoff."""
    handler = HANDLERS.get(job["kind"])
    lane = _lane(job["kind"])
    try:
        await _run_job_inner(job, handler, lane)
    except Exception as exc:  # noqa: BLE001
        # The job's own connection died mid-run (e.g. Postgres restarted). Record the
        # failure on a fresh one so the row doesn't sit in 'running' forever.
        print(f"[scheduler] job {job['id']} ({job['kind']}) bookkeeping failed: {exc}; re-queueing")
        try:
            async with db.pool().acquire() as conn:
                await conn.execute(
                    """UPDATE scrape_queue SET status='queued', attempts=attempts+1, last_error=$2,
                       not_before=now() + ($3 || ' seconds')::interval, updated_at=now()
                       WHERE id=$1 AND status='running'""",
                    job["id"], str(exc)[:500], str(_ERR_BACKOFF))
        except Exception as exc2:  # noqa: BLE001
            print(f"[scheduler] could not re-queue job {job['id']}: {exc2} (stale sweep will)")


def _backoff(err: str, attempts: int, blocked: bool) -> int:
    base, cap = (_BLOCK_BACKOFF, _MAX_BLOCK_BACKOFF) if blocked else (_ERR_BACKOFF, _MAX_ERR_BACKOFF)
    return min(cap, base * 2 ** min(max(attempts, 0), 8))


async def _run_job_inner(job: dict, handler, lane: str) -> None:
    async with db.pool().acquire() as conn:
        try:
            if handler is None:
                raise RuntimeError(f"unknown kind {job['kind']}")
            result = await handler(conn, job)
            if not (isinstance(result, dict) and result.get("lane_blocked")):
                _lane_blocks.pop(lane, None)        # the site is answering again
            recur = job["recur_seconds"]
            still_valid = recur and (job["expires_at"] is None or job["expires_at"] > _now_utc())
            if still_valid:
                await conn.execute(
                    """UPDATE scrape_queue SET status='queued', result=$2::jsonb,
                       last_error=NULL, attempts=0,
                       not_before=now() + ($3 || ' seconds')::interval, updated_at=now()
                       WHERE id=$1""", job["id"], json.dumps(result, default=str), str(recur))
            else:
                await conn.execute(
                    """UPDATE scrape_queue SET status='done', result=$2::jsonb,
                       last_error=NULL, updated_at=now() WHERE id=$1""",
                    job["id"], json.dumps(result, default=str))
        except Exception as exc:  # noqa: BLE001
            err = str(exc)[:500]
            blocked = _is_block(err)
            backoff = _backoff(err, job.get("attempts") or 0, blocked)
            if blocked:
                _note_block(lane)
            await conn.execute(
                """UPDATE scrape_queue SET status='queued', attempts=attempts+1,
                   last_error=$2, not_before=now() + ($3 || ' seconds')::interval,
                   updated_at=now() WHERE id=$1""", job["id"], err, str(backoff))
            print(f"[scheduler] job {job['id']} ({job['kind']}) failed: {err} (backoff {backoff}s)")


def _now_utc():
    import datetime as _dt
    return _dt.datetime.now(_dt.timezone.utc)


async def worker() -> None:
    print("[scheduler] worker started")
    # Re-queue jobs left 'running' by a previous backend restart (orphans).
    try:
        if db.is_up():
            async with db.pool().acquire() as conn:
                await conn.execute("UPDATE scrape_queue SET status='queued' WHERE status='running'")
                await _ensure_detail_backfill(conn)   # drain the existing facts backlog
                try:
                    await ensure_singletons(conn)     # news scan + research watch (orchestrator-agnostic)
                except Exception as exc:  # noqa: BLE001
                    print(f"[scheduler] ensure_singletons failed: {exc}")
                if settings.orchestrator == "python":
                    try:
                        await sync_locations(conn)    # reconcile recurring jobs from locations
                    except Exception as exc:  # noqa: BLE001
                        print(f"[scheduler] sync_locations at startup failed: {exc}")
                else:
                    print("[scheduler] orchestrator=n8n — Python recurring-job sync disabled")
    except Exception as exc:  # noqa: BLE001
        print(f"[scheduler] startup reset failed: {exc}")
    running: dict = {}     # lane -> asyncio.Task currently executing
    running_ids: dict = {} # lane -> scrape_queue.id of that task
    ready_at: dict = {}    # lane -> monotonic time it may next start (gentle gap)
    next_sweep = 0.0
    while True:
        try:
            if not db.is_up():
                await asyncio.sleep(TICK); continue
            # Re-queue orphans: 'running' rows with no live task (e.g. the lane task died
            # when Postgres restarted). Previously only done at backend startup, so two
            # Redfin jobs sat in 'running' for days.
            if time.monotonic() >= next_sweep:
                next_sweep = time.monotonic() + 600
                async with db.pool().acquire() as conn:
                    n = await conn.execute(
                        """UPDATE scrape_queue SET status='queued', updated_at=now()
                           WHERE status='running' AND updated_at < now() - ($1 || ' seconds')::interval
                             AND NOT (id = ANY($2::bigint[]))""",
                        str(_STALE_RUNNING_S), list(running_ids.values()))
                    if n and n != "UPDATE 0":
                        print(f"[scheduler] re-queued orphaned running jobs: {n}")
            # reap finished lane tasks; impose a TICK gap before that lane runs again
            for lane, t in list(running.items()):
                if t.done():
                    running.pop(lane)
                    running_ids.pop(lane, None)
                    ready_at[lane] = time.monotonic() + TICK
                    exc = t.exception()
                    if exc:
                        print(f"[scheduler] lane {lane} crashed: {exc}")
            now = time.monotonic()
            busy = (set(running) | {l for l, t0 in ready_at.items() if now < t0}
                    | {l for l, t0 in _lane_cooldown.items() if now < t0})
            job = await _claim_due(busy)
            if job:
                running[_lane(job["kind"])] = asyncio.create_task(_run_job(job))
                running_ids[_lane(job["kind"])] = job["id"]
                await asyncio.sleep(1)            # loop quickly to fill the other lanes
            else:
                await asyncio.sleep(3 if running else TICK)
        except Exception as exc:  # noqa: BLE001
            print(f"[scheduler] loop error: {exc}")
            await asyncio.sleep(TICK)
