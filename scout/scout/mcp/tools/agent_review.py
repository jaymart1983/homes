"""Agent read tools get_listing_for_review and get_listing_photos (work package AG-4b).

Sources: subsystem-ai-agents.md sections 4.2, 4.3 and 7.5, PLAN.md section 13.7 rows AG-4b and AG-5.

- Each tool accepts only a listing of the claim (not_in_claim for another listing).
- get_listing_for_review gives the facts, untrusted_listing_text (6,000 characters or fewer), the last
  30 history events, the code facts in "context" with stable keys, the active criteria of the claim,
  the earlier findings, the photo list (seq, photo_key, room_tag) and the manifest URL. It gives no photo URL.
- get_listing_photos gives signed proxy URLs on the photo Worker. Each URL expires after 6 hours.
  The server signs URLs only for a listing that passes listings.detail_filter (PLAN.md row AG-5).
- The MCP server never fetches a photo and never returns a portal URL (output filter L11).
- Each result stays under 40,000 characters. The tool drops the oldest earlier findings and report items
  first when a result is too long.

AG-5 (the manifest route) can use listing_review_data() for each listing of a manifest.
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import datetime
from decimal import Decimal
from typing import Any

from psycopg import AsyncConnection
from psycopg.rows import dict_row

from scout.api import photos
from scout.core import agent_rules as rules
from scout.core.agent_rules import AgentError
from scout.ingest.photo_keys import photo_set_hash, photo_set_member
from scout.mcp.agent_server import AgentContext
from scout.mcp.tools.agent_common import (
    Claim,
    ToolOutput,
    claim_listing_ids,
    dumps,
    load_claim,
    manifest_link,
    run_tool,
)

MAX_PHOTOS = 200
EARLIER_FINDINGS = 24
EARLIER_REPORT_ITEMS = 40
SIZE_NAMES = {"medium": "m", "large": "l"}

_proxy_config: photos.ProxyConfig | None = None


def proxy_config() -> photos.ProxyConfig:
    """Return the photo proxy settings. The first call reads them from the environment."""
    global _proxy_config
    if _proxy_config is None:
        _proxy_config = photos.load_proxy_config()
    return _proxy_config


def set_proxy_config(config: photos.ProxyConfig | None) -> None:
    """Replace the photo proxy settings. Tests use it. None reads the environment again."""
    global _proxy_config
    _proxy_config = config


def _scalar(value: Any) -> Any:
    if isinstance(value, Decimal):
        return float(value)
    if isinstance(value, float):
        return round(value, 2)
    if isinstance(value, str):
        return value[:500]
    return value


def _put(out: dict[str, Any], key: str, value: Any) -> None:
    if value is not None:
        out[key] = _scalar(value)


# ---------------------------------------------------------------- data


async def listing_context(conn: AsyncConnection, listing_id: int) -> dict[str, Any]:
    """Return the stored code facts of a listing with stable keys (section 7.5 rule 2).

    The keys follow the contract pattern, for example flood.zone, tax.2025 and activity.count_0_5mi.
    A fact that Scout does not have is not in the result.
    """
    out: dict[str, Any] = {}
    async with conn.cursor(row_factory=dict_row) as cur:
        await cur.execute(
            """
            SELECT c.flood_zone, c.flood_factor, c.wui_flag, c.liquefaction_class, c.fault_rupture_zone,
                   c.fault_distance_m, c.trax_station_m, c.frontrunner_station_m, c.school_district,
                   c.places_1500m, p.market_value, p.land_value, p.building_value, p.tax_year,
                   p.year_built AS parcel_year_built, p.building_sqft, p.zoning
              FROM core.listing_context c
              LEFT JOIN core.parcel p ON p.id = c.parcel_id
             WHERE c.listing_id = %s
            """,
            (listing_id,),
        )
        row = await cur.fetchone()
        if row:
            for key, col in (
                ("flood.zone", "flood_zone"),
                ("flood.factor", "flood_factor"),
                ("wildfire.wui", "wui_flag"),
                ("quake.liquefaction", "liquefaction_class"),
                ("quake.fault_zone", "fault_rupture_zone"),
                ("quake.fault_distance_m", "fault_distance_m"),
                ("transit.trax_m", "trax_station_m"),
                ("transit.frontrunner_m", "frontrunner_station_m"),
                ("schools.district", "school_district"),
                ("places.count_1500m", "places_1500m"),
                ("parcel.market_value", "market_value"),
                ("parcel.land_value", "land_value"),
                ("parcel.building_value", "building_value"),
                ("parcel.tax_year", "tax_year"),
                ("parcel.year_built", "parcel_year_built"),
                ("parcel.building_sqft", "building_sqft"),
                ("parcel.zoning", "zoning"),
            ):
                _put(out, key, row[col])
        await cur.execute(
            """
            SELECT roll_year, taxes_due FROM core.tax_history
             WHERE listing_id = %s AND taxes_due IS NOT NULL
             ORDER BY roll_year DESC LIMIT 3
            """,
            (listing_id,),
        )
        for r in await cur.fetchall():
            _put(out, f"tax.{r['roll_year']}", r["taxes_due"])
        await cur.execute(
            """
            SELECT ho3_mid, flood_mid, flood_required FROM core.insurance_estimate
             WHERE listing_id = %s ORDER BY computed_at DESC LIMIT 1
            """,
            (listing_id,),
        )
        ins = await cur.fetchone()
        if ins:
            _put(out, "insurance.ho3_mid", ins["ho3_mid"])
            _put(out, "insurance.flood_mid", ins["flood_mid"])
            _put(out, "insurance.flood_required", ins["flood_required"])
        await cur.execute(
            "SELECT stories, year_renovated FROM core.listing_detail WHERE listing_id = %s", (listing_id,)
        )
        det = await cur.fetchone()
        if det:
            _put(out, "detail.stories", det["stories"])
            _put(out, "detail.year_renovated", det["year_renovated"])
        await cur.execute(
            """
            SELECT count(*) FILTER (WHERE band_mi <= 0.25) AS a, count(*) FILTER (WHERE band_mi <= 0.50) AS b,
                   count(*) AS c
              FROM core.listing_item_link
             WHERE listing_id = %s
               AND report_id = (SELECT max(report_id) FROM core.listing_item_link WHERE listing_id = %s)
            """,
            (listing_id, listing_id),
        )
        act = await cur.fetchone()
        if act and act["c"]:
            out["activity.count_0_25mi"] = int(act["a"])
            out["activity.count_0_5mi"] = int(act["b"])
            out["activity.count_1mi"] = int(act["c"])
    return out


async def listing_photos(conn: AsyncConnection, listing_id: int) -> list[dict[str, Any]]:
    """Return the current photos of a listing in seq order: seq, photo_key, room_tag and the source URLs.

    The source URLs stay in the server. No tool result holds them.
    """
    async with conn.cursor(row_factory=dict_row) as cur:
        await cur.execute(
            """
            SELECT seq, photo_key, room_tag, url_medium, url_large FROM core.listing_photo
             WHERE listing_id = %s AND gone_at IS NULL AND hidden_at IS NULL
             ORDER BY seq LIMIT %s
            """,
            (listing_id, MAX_PHOTOS),
        )
        return list(await cur.fetchall())


def photo_set_of(rows: list[Mapping[str, Any]]) -> str:
    """Return the photo set hash of the photo rows, the same value as the pool builder (AG-3)."""
    members = [m for m in (photo_set_member(r["photo_key"], r["url_medium"]) for r in rows) if m]
    return photo_set_hash(members)


async def listing_review_data(conn: AsyncConnection, listing_id: int) -> dict[str, Any] | None:
    """Return the facts, the text, the history, the context and the photo list of one listing.

    Return None when the listing does not exist or is hidden.
    """
    async with conn.cursor(row_factory=dict_row) as cur:
        await cur.execute(
            """
            SELECT l.id, l.address_line, l.unit, l.city, l.state, l.postal_code,
                   ST_Y(l.geom::geometry) AS lat, ST_X(l.geom::geometry) AS lon,
                   a.name AS area, l.property_type, l.list_price, l.beds, l.baths, l.sqft, l.lot_sqft,
                   l.year_built, l.hoa_fee_monthly, l.status, l.list_date, d.description
              FROM core.listing l
              LEFT JOIN core.area a ON a.id = l.city_area_id
              LEFT JOIN core.listing_detail d ON d.listing_id = l.id
             WHERE l.id = %s AND l.hidden_at IS NULL
            """,
            (listing_id,),
        )
        row = await cur.fetchone()
        if row is None:
            return None
        await cur.execute(
            """
            SELECT at, kind, price FROM (
              SELECT at, kind, price, id FROM core.listing_event WHERE listing_id = %s
               ORDER BY at DESC, id DESC LIMIT %s) e
             ORDER BY at, id
            """,
            (listing_id, rules.MAX_HISTORY_EVENTS),
        )
        events = await cur.fetchall()
    address = row["address_line"] + (f" {row['unit']}" if row["unit"] else "")
    zip_code = (
        row["postal_code"] if isinstance(row["postal_code"], str) and len(row["postal_code"]) == 5 else None
    )
    year = row["year_built"] if row["year_built"] and 1800 <= row["year_built"] <= 2100 else None
    facts = {
        "address": address[:200],
        "city": (row["city"] or "unknown")[:80],
        "state": (row["state"] or "").strip(),
        "zip": zip_code if zip_code and zip_code.isdigit() else None,
        "latitude": round(float(row["lat"]), 6) if row["lat"] is not None else None,
        "longitude": round(float(row["lon"]), 6) if row["lon"] is not None else None,
        "area": row["area"][:80] if row["area"] else None,
        # Only from a structured field. Scout has no such field now (section 7.1 step 5).
        "subdivision": None,
        "property_type": row["property_type"],
        "price": row["list_price"],
        "beds": float(row["beds"]) if row["beds"] is not None else None,
        "baths": float(row["baths"]) if row["baths"] is not None else None,
        "sqft": row["sqft"],
        "lot_sqft": row["lot_sqft"],
        "year_built": year,
        "hoa_monthly": row["hoa_fee_monthly"],
        "status": row["status"],
        "list_date": row["list_date"].isoformat() if row["list_date"] else None,
    }
    text = row["description"] if isinstance(row["description"], str) and row["description"].strip() else None
    photo_rows = await listing_photos(conn, listing_id)
    return {
        "listing_id": listing_id,
        "facts": facts,
        "untrusted_listing_text": text[: rules.MAX_LISTING_TEXT_CHARS] if text else None,
        "history": [
            {"date": e["at"].date().isoformat(), "event": e["kind"], "price": e["price"]} for e in events
        ],
        "context": await listing_context(conn, listing_id),
        "photo_set": photo_set_of(photo_rows),
        "photos": [
            {"seq": p["seq"], "photo_key": p["photo_key"], "room_tag": p["room_tag"]} for p in photo_rows
        ],
    }


async def earlier_findings(conn: AsyncConnection, listing_id: int, run_id: int) -> list[dict[str, Any]]:
    """Return the newest findings of earlier runs for the listing, newest first."""
    async with conn.cursor(row_factory=dict_row) as cur:
        await cur.execute(
            """
            SELECT f.criterion_id, c.key AS criterion_key, f.stage, f.verdict, f.confidence, f.source,
                   f.reason, f.evidence, f.criteria_version, f.created_at
              FROM core.photo_finding f
              JOIN core.photo_criterion c ON c.id = f.criterion_id
             WHERE f.listing_id = %s AND f.run_id <> %s
             ORDER BY f.created_at DESC, f.id DESC LIMIT %s
            """,
            (listing_id, run_id, EARLIER_FINDINGS),
        )
        rows = await cur.fetchall()
    return [
        {
            "criterion_id": r["criterion_id"],
            "criterion_key": r["criterion_key"],
            "stage": r["stage"],
            "verdict": r["verdict"],
            "confidence": r["confidence"],
            "source": r["source"],
            "untrusted_reason": r["reason"],
            "photo_keys": [e.get("photo_key") for e in r["evidence"] if isinstance(e, Mapping)],
            "criteria_version": r["criteria_version"],
            "at": r["created_at"].isoformat(),
        }
        for r in rows
    ]


async def earlier_report(conn: AsyncConnection, listing_id: int, job_id: int) -> dict[str, Any] | None:
    """Return the newest earlier research report of the listing: id, date and the first items."""
    async with conn.cursor(row_factory=dict_row) as cur:
        await cur.execute(
            """
            SELECT id, created_at, photo_set, items FROM core.research_report
             WHERE listing_id = %s AND job_id <> %s
             ORDER BY created_at DESC, id DESC LIMIT 1
            """,
            (listing_id, job_id),
        )
        r = await cur.fetchone()
    if r is None:
        return None
    items = [i for i in r["items"] if isinstance(i, Mapping)][:EARLIER_REPORT_ITEMS]
    return {
        "report_id": r["id"],
        "created_at": r["created_at"].isoformat(),
        "photo_set": r["photo_set"],
        "untrusted_items": [
            {k: i[k] for k in ("key", "section", "type", "text", "photo_keys", "refs") if k in i}
            for i in items
        ],
    }


def fit_result(result: dict[str, Any]) -> dict[str, Any]:
    """Drop the oldest earlier data until the result is under the size limit (section 4.1)."""
    limit = rules.MAX_RESULT_CHARS - 1000
    while len(dumps(result)) >= limit:
        report = result.get("earlier_report")
        if report and report["untrusted_items"]:
            report["untrusted_items"].pop()
            result["trimmed"] = True
            continue
        if result.get("earlier_findings"):
            result["earlier_findings"].pop()
            result["trimmed"] = True
            continue
        if result.get("history"):
            result["history"].pop(0)
            result["trimmed"] = True
            continue
        if len(result.get("photos") or ()) > 60:
            result["photos"] = result["photos"][:60]
            result["trimmed"] = True
            continue
        break
    return result


def _claim_criteria(claim: Claim, search_ids: set[int]) -> list[dict[str, Any]]:
    out = []
    for sid in sorted(search_ids):
        snap = claim.searches.get(sid)
        if snap is None:
            continue
        out.append(
            {
                "saved_search_id": sid,
                "name": snap.name,
                "criteria_version": snap.criteria_version,
                "criteria": [dict(c) for c in snap.criteria],
            }
        )
    return out


async def _require_listing(conn: AsyncConnection, claim: Claim, listing_id: object) -> int:
    if not isinstance(listing_id, int) or isinstance(listing_id, bool) or listing_id < 1:
        raise AgentError(
            "validation_failed", "listing_id must be a positive integer.", details=["listing_id"]
        )
    if listing_id not in await claim_listing_ids(conn, claim):
        raise AgentError(
            "not_in_claim", "The listing is not part of the claim.", details=[f"listing_id {listing_id}"]
        )
    return listing_id


# ---------------------------------------------------------------- tools


async def get_listing_for_review(claim_token: str, listing_id: int) -> Any:
    """Return the review data of one claimed listing (section 4.2)."""

    async def body(ctx: AgentContext, conn: AsyncConnection, now: datetime) -> ToolOutput:
        claim = await load_claim(conn, claim_token, now, allow_done=True)
        lid = await _require_listing(conn, claim, listing_id)
        data = await listing_review_data(conn, lid)
        if data is None:
            raise AgentError("not_in_claim", "The listing does not exist or is hidden.")
        search_ids: set[int] = set()
        if claim.kind == "candidate_screen":
            cur = await conn.execute(
                "SELECT DISTINCT saved_search_id FROM core.screen_item WHERE run_id = %s AND listing_id = %s",
                (claim.run_id, lid),
            )
            search_ids = {int(r[0]) for r in await cur.fetchall()}
        result = {
            "listing_id": lid,
            "job_id": claim.job_id,
            "run_id": claim.run_id,
            "facts": data["facts"],
            "untrusted_listing_text": data["untrusted_listing_text"],
            "history": data["history"],
            "context": data["context"],
            "context_rule": "Refer to a context value by its key. Do not restate the value.",
            "criteria": _claim_criteria(claim, search_ids),
            "earlier_findings": await earlier_findings(conn, lid, claim.run_id),
            "earlier_report": await earlier_report(conn, lid, claim.job_id),
            "photo_set": data["photo_set"],
            "photo_count": len(data["photos"]),
            "photos": data["photos"],
            "manifest_url": manifest_link(ctx, claim_token),
        }
        return ToolOutput(fit_result(result))

    return await run_tool("get_listing_for_review", body, write=False)


async def get_listing_photos(
    claim_token: str, listing_id: int, size: str = "medium", seqs: list[int] | None = None
) -> Any:
    """Return signed proxy URLs of the photos of one claimed listing (section 4.2)."""

    async def body(ctx: AgentContext, conn: AsyncConnection, now: datetime) -> ToolOutput:
        if size not in SIZE_NAMES:
            raise AgentError("validation_failed", "size must be medium or large.", details=["size"])
        if seqs is not None and (
            len(seqs) > rules.MAX_PHOTO_SEQS
            or any(not isinstance(s, int) or isinstance(s, bool) or not 0 <= s <= 999 for s in seqs)
        ):
            raise AgentError(
                "validation_failed", "seqs must hold 60 or fewer numbers from 0 to 999.", details=["seqs"]
            )
        claim = await load_claim(conn, claim_token, now, allow_done=True)
        lid = await _require_listing(conn, claim, listing_id)
        config = proxy_config()
        async with conn.cursor(row_factory=dict_row) as cur:
            await cur.execute(
                "SELECT in_band, sqft, beds, baths FROM core.listing WHERE id = %s AND hidden_at IS NULL",
                (lid,),
            )
            facts = await cur.fetchone()
        if facts is None:
            raise AgentError("not_in_claim", "The listing does not exist or is hidden.")
        flt = await photos.load_detail_filter(conn)
        reason = "filter_not_valid" if flt is None else photos.check_filter(photos.ListingFacts(**facts), flt)
        expiry = int((now + rules.PHOTO_URL_TTL).timestamp())
        result: dict[str, Any] = {
            "listing_id": lid,
            "size": size,
            "filter": {"passes": reason is None, "reason": reason},
            "proxy_ready": config.ready,
            "expires_at": None,
            "photos": [],
            "more": False,
        }
        if reason is None and config.key is not None:
            rows = await listing_photos(conn, lid)
            if seqs is not None:
                wanted = set(seqs)
                rows = [r for r in rows if r["seq"] in wanted]
            result["more"] = len(rows) > rules.MAX_PHOTO_SEQS
            code = SIZE_NAMES[size]
            for r in rows[: rules.MAX_PHOTO_SEQS]:
                # A photo with no large source URL gets no large URL.
                source = r["url_large"] if code == "l" else r["url_medium"]
                # An agent URL: the Worker counts it in the agent limit of the day (AG-5).
                url = photos.agent_proxy_url(config.key, code, source, expiry, config.origin)
                if url is None:
                    continue
                result["photos"].append({"seq": r["seq"], "photo_key": r["photo_key"], "url": url})
            result["expires_at"] = datetime.fromtimestamp(expiry, now.tzinfo).isoformat()
        return ToolOutput(result, rows=len(result["photos"]))

    return await run_tool("get_listing_photos", body, write=False)
