"""
recreation.gov campground monitoring (API-first, camply-style).

Two public JSON endpoints, no API key required:
  - search:        /api/search?q=...&fg=camping              (discover facilities)
  - availability:  /api/camps/availability/campground/{id}/month?start_date=...
                   returns campsites -> { availabilities: { night_iso: STATUS } }

Pipeline:
  poll a watch (campground + date range) -> normalize per-site/night status ->
  append availability_snapshots (history, never overwritten) -> diff against the
  previous snapshot -> record unavailable->available transitions in
  availability_changes -> push them to ntfy (scout-alerts).
"""
from __future__ import annotations

import datetime as dt
from dataclasses import dataclass

import httpx

from ..config import settings
from . import ntfy

BASE = "https://www.recreation.gov"
_UA = ("Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) "
       "Chrome/124.0 Safari/537.36")
PROVIDER = "recreation_gov"

# recreation.gov status strings -> our normalized states.
_AVAILABLE = "available"


def _norm_status(raw: str) -> str:
    r = (raw or "").strip().lower()
    if r == "available":
        return _AVAILABLE
    if r in ("reserved",):
        return "reserved"
    if "not reservable" in r or "not available" in r or r == "nyr":
        return "unavailable"
    if "closed" in r:
        return "closed"
    return r or "unknown"


def _months_spanning(start: dt.date, end: dt.date) -> list[dt.date]:
    """First-of-month dates covering [start, end] (the API works per month)."""
    cur = start.replace(day=1)
    out = []
    while cur <= end:
        out.append(cur)
        cur = (cur.replace(day=28) + dt.timedelta(days=7)).replace(day=1)
    return out


@dataclass
class Facility:
    id: str
    name: str
    lat: float | None
    lng: float | None
    preview_image_url: str | None


async def search(query: str, *, limit: int = 10) -> list[Facility]:
    async with httpx.AsyncClient(headers={"User-Agent": _UA}, timeout=15.0) as c:
        r = await c.get(f"{BASE}/api/search", params={"q": query, "size": limit, "fg": "camping"})
        r.raise_for_status()
        out = []
        for x in r.json().get("results", []):
            if x.get("entity_type") != "campground":
                continue
            out.append(Facility(
                id=str(x.get("entity_id")),
                name=x.get("name") or "",
                lat=float(x["latitude"]) if x.get("latitude") else None,
                lng=float(x["longitude"]) if x.get("longitude") else None,
                preview_image_url=x.get("preview_image_url"),
            ))
        return out


async def discover(conn, query: str, *, limit: int = 50) -> dict:
    """Search recreation.gov + upsert campground facilities (location only, no
    availability). Used to bulk-populate the map for a state/area."""
    facs = await search(query, limit=limit)
    new = 0
    for f in facs:
        if f.lat is None or f.lng is None:
            continue
        existed = await conn.fetchval("SELECT 1 FROM campgrounds WHERE id=$1", f.id)
        await conn.execute(
            """INSERT INTO campgrounds (id, provider, name, geom, meta)
               VALUES ($1,$2,$3, ST_MakePoint($4,$5)::geography,
                       jsonb_build_object('preview_image_url', $6::text))
               ON CONFLICT (id) DO UPDATE SET name=EXCLUDED.name, geom=EXCLUDED.geom""",
            f.id, PROVIDER, f.name, f.lng, f.lat, f.preview_image_url)
        if not existed:
            new += 1
    return {"query": query, "fetched": len(facs), "new": new}


async def fetch_availability(campground_id: str, month: dt.date) -> dict:
    """Raw month availability JSON for a campground (month = first of month)."""
    start = month.strftime("%Y-%m-01T00:00:00.000Z")
    url = f"{BASE}/api/camps/availability/campground/{campground_id}/month"
    async with httpx.AsyncClient(headers={"User-Agent": _UA}, timeout=30.0) as c:
        r = await c.get(url, params={"start_date": start})
        r.raise_for_status()
        return r.json()


async def live_availability(campground_id: str, start: dt.date, end: dt.date) -> dict:
    """Pull availability LIVE from recreation.gov for [start,end]; return available
    site-nights. No DB write — this is the on-demand 'check dates' lookup."""
    available, sites_seen = [], set()
    for month in _months_spanning(start, end):
        try:
            data = await fetch_availability(campground_id, month)
        except Exception as exc:  # noqa: BLE001
            print(f"[recreation] live fetch failed {campground_id} {month}: {exc}")
            continue
        for site in data.get("campsites", {}).values():
            sid = str(site.get("campsite_id"))
            sites_seen.add(sid)
            for night_iso, raw in site.get("availabilities", {}).items():
                night = dt.datetime.fromisoformat(night_iso.replace("Z", "+00:00")).date()
                if night < start or night > end:
                    continue
                if _norm_status(raw) == _AVAILABLE:
                    available.append({"site_id": sid, "site": site.get("site"),
                                      "loop": site.get("loop"), "night": night.isoformat()})
    available.sort(key=lambda x: (x["night"], x["site"] or ""))
    nights = sorted({a["night"] for a in available})
    return {"campground_id": campground_id, "sites": len(sites_seen),
            "available_count": len(available), "available_nights": nights,
            "available": available[:300]}


async def _latest_status(conn, campground_id: str, site_id: str, night: dt.date) -> str | None:
    return await conn.fetchval(
        """SELECT status FROM availability_snapshots
           WHERE campground_id=$1 AND site_id=$2 AND night=$3
           ORDER BY observed_at DESC LIMIT 1""",
        campground_id, site_id, night,
    )


async def poll_campground(conn, campground_id: str, start: dt.date, end: dt.date,
                          *, name: str | None = None, notify: bool = True) -> dict:
    """
    Snapshot availability for one campground over [start, end]; diff vs the prior
    snapshot; record + (optionally) notify newly-available site/nights.
    Returns a summary dict.
    """
    snap_rows: list[tuple] = []
    changes: list[dict] = []
    sites_seen: set[str] = set()

    for month in _months_spanning(start, end):
        try:
            data = await fetch_availability(campground_id, month)
        except Exception as exc:  # noqa: BLE001
            print(f"[recreation] fetch failed {campground_id} {month}: {exc}")
            continue
        for site in data.get("campsites", {}).values():
            site_id = str(site.get("campsite_id"))
            sites_seen.add(site_id)
            # keep a sites row up to date (loop/site label, attributes)
            await conn.execute(
                """INSERT INTO sites (id, campground_id, name, attributes)
                   VALUES ($1,$2,$3,$4::jsonb)
                   ON CONFLICT (id) DO UPDATE SET name=EXCLUDED.name,
                     attributes=EXCLUDED.attributes""",
                f"{PROVIDER}:{site_id}", campground_id,
                f"{site.get('loop','')} #{site.get('site','')}".strip(),
                '{"reserve_type":"%s"}' % site.get("campsite_reserve_type", ""),
            )
            for night_iso, raw_status in site.get("availabilities", {}).items():
                night = dt.datetime.fromisoformat(night_iso.replace("Z", "+00:00")).date()
                if night < start or night > end:
                    continue
                status = _norm_status(raw_status)
                prev = await _latest_status(conn, campground_id, site_id, night)
                snap_rows.append((PROVIDER, campground_id, site_id, night, status))
                if notify and status == _AVAILABLE and prev not in (None, _AVAILABLE):
                    changes.append({
                        "campground_id": campground_id, "site_id": site_id,
                        "night": night, "from_status": prev, "to_status": status,
                        "loop": site.get("loop"), "site": site.get("site"),
                    })

    if snap_rows:
        await conn.executemany(
            """INSERT INTO availability_snapshots
               (provider, campground_id, site_id, night, status)
               VALUES ($1,$2,$3,$4,$5)""",
            snap_rows,
        )
    for ch in changes:
        await conn.execute(
            """INSERT INTO availability_changes
               (campground_id, site_id, night, from_status, to_status)
               VALUES ($1,$2,$3,$4,$5)""",
            ch["campground_id"], ch["site_id"], ch["night"],
            ch["from_status"], ch["to_status"],
        )

    if notify and changes:
        from ..notifications import notify as push_notify
        label = name or campground_id
        nights = sorted({c["night"] for c in changes})
        msg = (f"{len(changes)} site-night(s) opened at {label}: "
               + ", ".join(n.isoformat() for n in nights[:6]))
        await push_notify(
            "campground", "Campsite opened up", msg,
            data={"campground_id": campground_id, "changes": len(changes),
                  "url": f"{BASE}/camping/campgrounds/{campground_id}",
                  "link": f"modal=campground:{campground_id}"})

    return {
        "campground_id": campground_id,
        "sites": len(sites_seen),
        "snapshots": len(snap_rows),
        "newly_available": len(changes),
        "changes": changes,
    }


async def run_poll(conn, *, notify: bool = True) -> dict:
    """Poll every enabled campground watch; track the run in job_runs."""
    watches = await conn.fetch(
        """SELECT w.campground_id, w.start_date, w.end_date, c.name
           FROM campground_watches w
           LEFT JOIN campgrounds c ON c.id = w.campground_id
           WHERE w.enabled = TRUE"""
    )
    job_id = "campground-poll"
    await conn.execute(
        """INSERT INTO scrape_jobs (id, kind, target, enabled)
           VALUES ($1,'campground','recreation_gov',TRUE)
           ON CONFLICT (id) DO NOTHING""", job_id)
    run_id = await conn.fetchval(
        "INSERT INTO job_runs (job_id, status) VALUES ($1,'running') RETURNING id", job_id)

    results, total_changes, total_snaps = [], 0, 0
    try:
        for w in watches:
            res = await poll_campground(
                conn, w["campground_id"], w["start_date"], w["end_date"],
                name=w["name"], notify=notify)
            results.append(res)
            total_changes += res["newly_available"]
            total_snaps += res["snapshots"]
        await conn.execute(
            "UPDATE job_runs SET status='ok', finished_at=now(), rows_written=$2 WHERE id=$1",
            run_id, total_snaps)
    except Exception as exc:  # noqa: BLE001
        await conn.execute(
            "UPDATE job_runs SET status='error', finished_at=now(), error=$2 WHERE id=$1",
            run_id, str(exc)[:500])
        raise
    return {"watches": len(watches), "newly_available": total_changes,
            "snapshots": total_snaps, "results": results}
