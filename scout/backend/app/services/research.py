"""Research / feasibility tracker. Each item holds the user's notes and links to an
address/listing + area. `run_watch` diffs the linked listing (price/status/delisted),
finds new nearby listings, and matches fresh news_items — emitting research_events +
notifications (in-app feed + WebSocket + ntfy) on any change."""
from __future__ import annotations

import json

from .. import db
from ..notifications import notify

_NOTIFY_KEYS = ("price", "status", "new_in_area", "delisted", "news")


def _jget(v, default):
    if v is None:
        return default
    return json.loads(v) if isinstance(v, str) else v


def _item(r) -> dict:
    d = dict(r)
    d["notify"] = _jget(d.get("notify"), {})
    d["keywords"] = list(d.get("keywords") or [])
    for k in ("created_at", "updated_at", "checked_at"):
        if d.get(k) is not None:
            d[k] = d[k].isoformat()
    return d


# ───────────────────────── CRUD ─────────────────────────

async def list_items() -> list[dict]:
    async with db.pool().acquire() as c:
        rows = await c.fetch(
            """SELECT ri.*,
                      l.address AS listing_address, l.price AS listing_price,
                      l.status AS listing_status, l.thumbnail_url AS listing_thumb,
                      (SELECT count(*) FROM research_events e
                         WHERE e.item_id=ri.id AND NOT e.seen) AS unseen
               FROM research_items ri
               LEFT JOIN listings l ON l.id = ri.listing_id
               ORDER BY ri.updated_at DESC""")
    return [_item(r) for r in rows]


async def get_item(item_id: int) -> dict | None:
    async with db.pool().acquire() as c:
        r = await c.fetchrow("SELECT * FROM research_items WHERE id=$1", item_id)
        if not r:
            return None
        d = _item(r)
        evs = await c.fetch(
            "SELECT * FROM research_events WHERE item_id=$1 ORDER BY created_at DESC LIMIT 200", item_id)
        d["events"] = [{**dict(e), "data": _jget(e["data"], {}),
                        "created_at": e["created_at"].isoformat()} for e in evs]
        if d.get("listing_id"):
            lst = await c.fetchrow(
                "SELECT id, address, price, status, thumbnail_url FROM listings WHERE id=$1", d["listing_id"])
            d["listing"] = dict(lst) if lst else None
    return d


async def create_item(body: dict) -> dict:
    notify_spec = {k: True for k in _NOTIFY_KEYS}
    notify_spec.update({k: bool(v) for k, v in (body.get("notify") or {}).items() if k in _NOTIFY_KEYS})
    async with db.pool().acquire() as c:
        row = await c.fetchrow(
            """INSERT INTO research_items (title, area, address, location_id, notes,
                   keywords, notify, lat, lng, radius_mi)
               VALUES ($1,$2,$3,$4,$5,$6,$7::jsonb,$8,$9,$10) RETURNING id""",
            body["title"], body.get("area"), body.get("address"), body.get("location_id"),
            body.get("notes"), list(body.get("keywords") or []), json.dumps(notify_spec),
            body.get("lat"), body.get("lng"), int(body.get("radius_mi") or 10))
        iid = row["id"]
    if body.get("listing_id"):
        await link_listing(iid, body["listing_id"])
    return await get_item(iid)


async def update_item(item_id: int, body: dict) -> dict | None:
    sets, args = [], []
    cols = {"title": "title", "area": "area", "address": "address", "notes": "notes",
            "location_id": "location_id", "lat": "lat", "lng": "lng",
            "radius_mi": "radius_mi", "enabled": "enabled"}
    for key, col in cols.items():
        if key in body:
            args.append(body[key]); sets.append(f"{col}=${len(args)}")
    if "keywords" in body:
        args.append(list(body["keywords"] or [])); sets.append(f"keywords=${len(args)}")
    if "notify" in body:
        spec = {k: bool(v) for k, v in (body["notify"] or {}).items() if k in _NOTIFY_KEYS}
        args.append(json.dumps(spec)); sets.append(f"notify=${len(args)}::jsonb")
    if not sets:
        return await get_item(item_id)
    args.append(item_id)
    async with db.pool().acquire() as c:
        await c.execute(
            f"UPDATE research_items SET {', '.join(sets)}, updated_at=now() WHERE id=${len(args)}", *args)
    return await get_item(item_id)


async def delete_item(item_id: int) -> None:
    async with db.pool().acquire() as c:
        await c.execute("DELETE FROM research_items WHERE id=$1", item_id)


async def link_listing(item_id: int, listing_id: str | None) -> dict | None:
    """Attach (or detach with None) a listing; snapshot its price/status/coords."""
    async with db.pool().acquire() as c:
        if listing_id:
            lst = await c.fetchrow(
                """SELECT id, address, price, status,
                          ST_Y(geom::geometry) AS lat, ST_X(geom::geometry) AS lng
                   FROM listings WHERE id=$1""", listing_id)
            if not lst:
                return None
            await c.execute(
                """UPDATE research_items SET listing_id=$2, last_price=$3, last_status=$4,
                       address=COALESCE(address,$5),
                       lat=COALESCE(lat,$6), lng=COALESCE(lng,$7), updated_at=now()
                   WHERE id=$1""",
                item_id, lst["id"], lst["price"], lst["status"], lst["address"],
                lst["lat"], lst["lng"])
        else:
            await c.execute(
                "UPDATE research_items SET listing_id=NULL, updated_at=now() WHERE id=$1", item_id)
    return await get_item(item_id)


async def search_listings(q: str, limit: int = 12) -> list[dict]:
    """Address/listing search for the link UI."""
    async with db.pool().acquire() as c:
        rows = await c.fetch(
            """SELECT id, address, price, status, source_site FROM listings
               WHERE address ILIKE $1 ORDER BY last_seen DESC LIMIT $2""", f"%{q}%", limit)
    return [dict(r) for r in rows]


async def mark_seen(item_id: int) -> None:
    async with db.pool().acquire() as c:
        await c.execute("UPDATE research_events SET seen=TRUE WHERE item_id=$1", item_id)


# ───────────────────────── the watch ─────────────────────────

def _terms(it: dict) -> list[str]:
    terms = [k for k in (it.get("keywords") or []) if k]
    if it.get("address"):
        terms.append(it["address"])
    if it.get("area"):
        terms.append(it["area"].split(",")[0].strip())   # the city word
    # de-dup, keep terms long enough to be meaningful
    seen, out = set(), []
    for t in terms:
        t = t.strip()
        if len(t) >= 3 and t.lower() not in seen:
            seen.add(t.lower()); out.append(t)
    return out


async def _event(conn, it: dict, kind: str, summary: str, data: dict, do_notify: bool) -> int:
    await conn.execute(
        "INSERT INTO research_events (item_id, kind, summary, data) VALUES ($1,$2,$3,$4::jsonb)",
        it["id"], kind, summary, json.dumps(data))
    if do_notify:
        await notify("research", it["title"], summary,
                     data={"item_id": it["id"], "kind": kind, **data})
    return 1


async def run_watch(conn, *, item_id: int | None = None, do_notify: bool = True) -> dict:
    where = "WHERE enabled=TRUE" + (" AND id=$1" if item_id else "")
    args = [item_id] if item_id else []
    rows = await conn.fetch(f"SELECT * FROM research_items {where}", *args)
    events = 0
    for r in rows:
        it = _item(r)
        nf = it["notify"] or {}
        since = r["updated_at"]   # last pass time (bumped below)

        # 1) linked listing: price / status / delisted
        if it.get("listing_id"):
            lst = await conn.fetchrow(
                "SELECT id, price, status FROM listings WHERE id=$1", it["listing_id"])
            if lst is None:
                if nf.get("delisted", True) and it.get("last_status") != "delisted":
                    events += await _event(conn, it, "delisted",
                                           f"Listing {it['listing_id']} is no longer listed", {}, do_notify)
                await conn.execute(
                    "UPDATE research_items SET last_status='delisted' WHERE id=$1", it["id"])
            else:
                if (nf.get("price", True) and lst["price"] is not None
                        and it.get("last_price") is not None and lst["price"] != it["last_price"]):
                    delta = lst["price"] - it["last_price"]
                    arrow = "▼" if delta < 0 else "▲"
                    events += await _event(conn, it, "price",
                                           f"Price {arrow} ${abs(delta):,} → ${lst['price']:,}",
                                           {"old": it["last_price"], "new": lst["price"]}, do_notify)
                if (nf.get("status", True) and lst["status"]
                        and lst["status"] != (it.get("last_status") or "")):
                    events += await _event(conn, it, "status",
                                           f"Status: {it.get('last_status') or '—'} → {lst['status']}",
                                           {"old": it.get("last_status"), "new": lst["status"]}, do_notify)
                await conn.execute(
                    "UPDATE research_items SET last_price=$2, last_status=$3 WHERE id=$1",
                    it["id"], lst["price"], lst["status"])

        # 2) new listings near the item (first seen since last pass)
        if nf.get("new_in_area", True) and it.get("lat") is not None and it.get("lng") is not None:
            near = await conn.fetch(
                """SELECT id, address, price FROM listings
                   WHERE first_seen > $4 AND id <> COALESCE($5,'')
                     AND ST_DWithin(geom, ST_MakePoint($2,$3)::geography, $1 * 1609.34)
                   ORDER BY first_seen DESC LIMIT 10""",
                it["radius_mi"], it["lng"], it["lat"], since, it.get("listing_id") or "")
            for n in near:
                dup = await conn.fetchval(
                    "SELECT 1 FROM research_events WHERE item_id=$1 AND kind='new_listing' AND data->>'listing_id'=$2",
                    it["id"], n["id"])
                if dup:
                    continue
                price = f" — ${n['price']:,}" if n["price"] else ""
                events += await _event(conn, it, "new_listing",
                                       f"New nearby: {n['address'] or n['id']}{price}",
                                       {"listing_id": n["id"]}, do_notify)

        # 3) matching news (fresh items whose title/summary mention a term)
        if nf.get("news", True):
            terms = _terms(it)
            if terms:
                likes = " OR ".join(
                    [f"(title ILIKE ${i+2} OR summary ILIKE ${i+2})" for i in range(len(terms))])
                qargs = [since] + [f"%{t}%" for t in terms]
                hits = await conn.fetch(
                    f"""SELECT id, title, url, source FROM news_items
                        WHERE created_at > $1 AND ({likes})
                        ORDER BY created_at DESC LIMIT 8""", *qargs)
                for h in hits:
                    dup = await conn.fetchval(
                        "SELECT 1 FROM research_events WHERE item_id=$1 AND kind='news' AND data->>'url'=$2",
                        it["id"], h["url"])
                    if dup:
                        continue
                    events += await _event(conn, it, "news", f"News: {h['title'][:90]}",
                                           {"url": h["url"], "source": h["source"], "title": h["title"]}, do_notify)

        await conn.execute(
            "UPDATE research_items SET updated_at=now(), checked_at=now() WHERE id=$1", it["id"])
    return {"items": len(rows), "events": events}
