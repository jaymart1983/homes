"""Listing API for the map, the card and the listing view (subsystem-listings.md 6.6 P7 and 7.1, row L11).

Rules:
- Each route needs a full session.
- Each response uses an explicit field list. No response has a source photo URL (E-8).
- The detail response has a photo summary. The cover photo is a signed proxy URL on img.scoutguide.net.
  The server signs it only for a listing that passes listings.detail_filter (L10 rule).
- The output filter runs on each response. For a listing that passes the detail filter, it replaces each
  ssl.cdn-redfin.com/photo/ URL in the text with a signed proxy URL. It replaces each other portal image
  URL with the text "[portal image URL removed]".
- Portal page links (for example Redfin) are plain URLs in the response. The server never opens them.
  The web app shows them as text and opens one only on a tap.
- Z-02 (OWNER-DECISIONS.md, "Open in Zillow or Redfin"): the listing view has a Redfin link and a Zillow
  link. Redfin: https://www.redfin.com + the stored Redfin path. Zillow:
  https://www.zillow.com/homedetails/<zpid>_zpid/, built from the zpid. The field zillow_subtype holds the
  Zillow subtype of the listing for the badge of the listing panel.
  A listing with no zpid gets the Zillow address link (2026-11-20, zillow_address_url):
  https://www.zillow.com/homes/<address slug>_rb/. The zpid link wins when the listing has a zpid.
- The GeoJSON route sends an ETag. A request with a matching If-None-Match gets 304.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from datetime import UTC, datetime
from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response, status
from psycopg.rows import dict_row

from scout.api import photos
from scout.api.output_filter import Signer, scrub
from scout.api.read import GEOJSON_MEDIA_TYPE, LEGACY_NOTE, _bbox, etag_response
from scout.auth.deps import check_change, get_pools, require_user

router = APIRouter(
    prefix="/api", tags=["listings"], dependencies=[Depends(require_user), Depends(check_change)]
)

# Listing fields that the map and the card get. No field holds a photo URL or a portal URL.
LISTING_FIELDS = (
    "address_line",
    "unit",
    "city",
    "state",
    "postal_code",
    "status",
    "list_price",
    "list_date",
    "beds",
    "baths",
    "sqft",
    "lot_sqft",
    "year_built",
    "property_type",
    "hoa_fee_monthly",
    "open_house_at",
    "in_band",
    "price_known",
    "is_builder_plan",
    "listing_kind",
    "photo_count",
    "city_area_id",
)
# Extra fields of the listing view.
LISTING_DETAIL_FIELDS = (
    "county",
    "status_detail",
    "off_market_date",
    "mls_name",
    "mls_number",
    "listing_agent",
    "listing_office",
    "zip_area_id",
    "detail_state",
    "first_seen_at",
    "last_seen_at",
)
# Fields of core.listing_detail. The output filter runs on each text and each JSON value.
DETAIL_FIELDS = (
    "description",
    "parcel_apn",
    "stories",
    "year_renovated",
    "tax_history",
    "insurance_estimate",
    "property_tax_rate",
    "schools",
    "amenities",
    "walk_score",
    "mls_source_name",
    "mls_disclaimer",
    "fetched_at",
)
# Origins of the portal page links. The listing view shows them as text and opens them only on a tap.
PORTAL_ORIGINS = {
    "redfin": ("Redfin", "https://www.redfin.com"),
    "realtor": ("Realtor.com", "https://www.realtor.com"),
}
_PORTAL_PATH_RE = re.compile(r"^/(?!/)[A-Za-z0-9._~!$&'()*+,;=:@%/-]{1,400}$")
# Z-02: the Zillow link form. The link comes from the zpid, not from the stored path.
ZILLOW_LINK = ("Zillow", "https://www.zillow.com/homedetails/{zpid}_zpid/")
_ZPID_RE = re.compile(r"[0-9]{1,12}")
# The Zillow address link of a listing with no zpid (2026-11-20). Example:
# https://www.zillow.com/homes/11289-S-Aqua-St,-South-Jordan,-UT-84009_rb/
# The slug has only ASCII letters, ASCII digits, "-" and ",". It starts with the house number.
# It has no "/", no ".", no "%", no "?" and no "#", so it has no other path, no query and no fragment.
# The web app checks the same form (scout/web/src/lib/listing/links.ts, zillowUrl).
ZILLOW_ADDRESS_LINK = "https://www.zillow.com/homes/{slug}_rb/"
ZILLOW_SLUG_MAX = 200
_SLUG_WORD_RE = re.compile(r"[A-Za-z0-9]+")
_SLUG_PART = r"[A-Za-z0-9]+(?:-[A-Za-z0-9]+)*"
ZILLOW_SLUG_RE = re.compile(rf"[0-9][A-Za-z0-9]*(?:-[A-Za-z0-9]+)*(?:,-{_SLUG_PART}){{1,3}}")
_ZIP5_RE = re.compile(r"[0-9]{5}")
# The subtypes of core.listing_zillow.subtype.
ZILLOW_SUBTYPES = frozenset({"agent", "fsbo", "auction", "bank_owned", "new_construction", "builder_plan"})


# The future open house starts of a listing for the map filter "Open house", in time order, 10 or fewer.
# They come from open_house_at and the open_house events (the listing panel merges the same two).
# No future open house: null.
OPEN_HOUSES_SQL = """(SELECT json_agg(oh.t ORDER BY oh.t)
      FROM (SELECT l.open_house_at AS t WHERE l.open_house_at >= now()
            UNION
            SELECT e.at FROM core.listing_event e
             WHERE e.listing_id = l.id AND e.kind = 'open_house' AND e.at >= now()
            ORDER BY 1 LIMIT 10) oh)"""


def _props_sql(fields: tuple[str, ...], *extra: str) -> str:
    # The field names are constants in this module, not user input.
    parts = [f"'{f}', l.{f}" for f in fields] + list(extra)
    parts += [
        "'source', s.slug",
        "'legacy', s.slug LIKE 'legacy%%'",
        f"'data_note', CASE WHEN s.slug LIKE 'legacy%%' THEN '{LEGACY_NOTE}' END",
    ]
    return "json_build_object(" + ", ".join(parts) + ")"


def _first_zillow_row(rows: list[dict]) -> dict | None:
    """Return the first Zillow row with a valid zpid. The caller sorts the rows."""
    for row in rows:
        zpid = row.get("external_id")
        if row.get("scheme") == "zillow" and isinstance(zpid, str) and _ZPID_RE.fullmatch(zpid):
            return row
    return None


def _slug_words(value: Any) -> str:
    """Return the ASCII letters and digits of a text, with "-" between the words. Each other character
    separates two words. A value that is not a text gives an empty text."""
    return "-".join(_SLUG_WORD_RE.findall(value)) if isinstance(value, str) else ""


def zillow_address_url(address: Mapping[str, Any] | None) -> str | None:
    """Return the Zillow address link of a listing, or None.

    The slug is the street (with the unit), the city, and the state with the ZIP code, joined by ",-".
    Each space becomes "-". Each character that is not an ASCII letter or digit is dropped.
    Rules:
    1. The street must start with a house number (a digit). No house number gives no link.
    2. The street needs a second part: the city, or the state and ZIP code.
    3. Only the first 5 digits of the ZIP code count.
    4. A slug longer than ZILLOW_SLUG_MAX or with another form gives no link.
    """
    if not address:
        return None
    street = _slug_words(address.get("address_line"))
    unit = _slug_words(address.get("unit"))
    if street and unit and not street.lower().endswith("-" + unit.lower()):
        street = f"{street}-Unit-{unit}"
    postal = address.get("postal_code")
    zip5 = _ZIP5_RE.match(postal) if isinstance(postal, str) else None
    state_zip = "-".join(p for p in (_slug_words(address.get("state")), zip5.group(0) if zip5 else "") if p)
    parts = [p for p in (street, _slug_words(address.get("city")), state_zip) if p]
    slug = ",-".join(parts)
    if not street or len(parts) < 2 or len(slug) > ZILLOW_SLUG_MAX or not ZILLOW_SLUG_RE.fullmatch(slug):
        return None
    return ZILLOW_ADDRESS_LINK.format(slug=slug)


def portal_links(rows: list[dict], address: Mapping[str, Any] | None = None) -> list[dict]:
    """Return the portal page links of a listing.

    A path that is not a plain path gives no link. The Zillow link comes from the zpid (external_id).
    Only the first Zillow row with a valid zpid gives a link. With no such row, the Zillow link is the
    address link of the listing (zillow_address_url). The server never opens a link.
    """
    links = []
    for row in rows:
        origin = PORTAL_ORIGINS.get(row["scheme"])
        path = row.get("portal_path")
        if origin is None or not isinstance(path, str) or not _PORTAL_PATH_RE.fullmatch(path):
            continue
        label, base = origin
        links.append({"scheme": row["scheme"], "label": label, "url": base + path})
    zillow = _first_zillow_row(rows)
    label, form = ZILLOW_LINK
    if zillow is not None:
        links.append({"scheme": "zillow", "label": label, "url": form.format(zpid=zillow["external_id"])})
    else:
        url = zillow_address_url(address)
        if url is not None:
            links.append({"scheme": "zillow", "label": label, "url": url})
    return links


def zillow_subtype(rows: list[dict]) -> str | None:
    """Return the Zillow subtype of the row that gives the Zillow link. None if there is no such row."""
    zillow = _first_zillow_row(rows)
    subtype = zillow.get("subtype") if zillow is not None else None
    return subtype if subtype in ZILLOW_SUBTYPES else None


async def photo_summary(
    conn: Any, facts: photos.ListingFacts, listing_id: int, config: photos.ProxyConfig, now: datetime
) -> tuple[dict, Signer | None]:
    """Return the photo summary of one listing and the signer for its text.

    The signer is None when the listing fails the detail filter or the app has no proxy key.
    """
    flt = await photos.load_detail_filter(conn)
    reason = "filter_not_valid" if flt is None else photos.check_filter(facts, flt)
    cur = await conn.execute(
        """
        SELECT seq, url_medium, url_large FROM core.listing_photo
         WHERE listing_id = %s AND gone_at IS NULL
         ORDER BY seq
        """,
        (listing_id,),
    )
    rows = await cur.fetchall()
    summary: dict[str, Any] = {
        "count": len(rows),
        "passes_filter": reason is None,
        "reason": reason,
        "message": photos.FILTER_MESSAGE if reason else None,
        "proxy_ready": config.ready,
        "cover": None,
        "expires_at": None,
    }
    if reason is not None or config.key is None:
        return summary, None
    key, origin = config.key, config.origin
    expiry = photos.expiry_for(now)

    def signer(url: str) -> str | None:
        return photos.proxy_url(key, "m", url, expiry, origin)

    for seq, medium, large in rows:
        medium_url = photos.proxy_url(key, "m", medium, expiry, origin)
        if medium_url is None:
            continue
        large_url = photos.proxy_url(key, "l", large, expiry, origin) if large else None
        summary["cover"] = {"seq": seq, "medium": medium_url, "large": large_url}
        summary["expires_at"] = datetime.fromtimestamp(expiry, UTC).isoformat()
        break
    return summary, signer


@router.get("/listings.geojson")
async def listings_geojson(
    request: Request,
    bbox: Annotated[str | None, Query(max_length=100)] = None,
) -> Response:
    """Return the visible listings as a GeoJSON FeatureCollection. Hidden rows are not in the result.

    The result holds builder plans and out-of-band rows. The web app hides them by default.
    """
    box = _bbox(bbox)
    where = "l.hidden_at IS NULL"
    params: dict[str, Any] = {}
    if box:
        where += " AND l.geom && ST_MakeEnvelope(%(w)s, %(s)s, %(e)s, %(n)s, 4326)::geography"
        params = dict(zip(("w", "s", "e", "n"), box, strict=True))
    sql = f"""
        SELECT json_build_object(
                 'type', 'FeatureCollection',
                 'features', coalesce(json_agg(f.feature ORDER BY f.id), '[]'::json))
          FROM (SELECT l.id, json_build_object(
                         'type', 'Feature',
                         'id', l.id,
                         'geometry', ST_AsGeoJSON(l.geom::geometry, 6)::json,
                         'properties', {_props_sql(LISTING_FIELDS, f"'open_houses', {OPEN_HOUSES_SQL}")})
                         AS feature
                  FROM core.listing l
                  JOIN core.source s ON s.id = l.source_id
                 WHERE {where}) f
    """  # noqa: S608 - each name in the text is a module constant. Values are bound.
    async with get_pools(request).app.connection() as conn:
        cur = await conn.execute(sql, params)
        row = await cur.fetchone()
    return etag_response(
        request, row[0] if row else {"type": "FeatureCollection", "features": []}, GEOJSON_MEDIA_TYPE
    )


MAX_CARDS = 30


@router.get("/listings/cards")
async def listing_cards(
    request: Request, ids: Annotated[str, Query(max_length=400, pattern=r"^[0-9]+(,[0-9]+)*$")]
) -> dict:
    """Return small cards of visible listings (round 4): the facts and one signed thumbnail.

    The File view and AiF show a list of 3 or more listings as cards. ids: 30 or fewer, in the asked order.
    The thumbnail is the cover photo as a signed proxy URL (E-7). A listing that fails the detail filter
    gets no thumbnail.
    """
    wanted = list(dict.fromkeys(int(v) for v in ids.split(",")))[:MAX_CARDS]
    config = photos.proxy_config(request)
    now = datetime.now(UTC)
    async with get_pools(request).app.connection() as conn:
        async with conn.cursor(row_factory=dict_row) as cur:
            await cur.execute(
                """
                SELECT l.id, l.address_line, l.city, l.list_price, l.beds, l.baths, l.sqft, l.status,
                       l.in_band,
                       round(ST_Y(l.geom::geometry)::numeric, 6) AS lat,
                       round(ST_X(l.geom::geometry)::numeric, 6) AS lon
                  FROM core.listing l
                 WHERE l.id = ANY(%s) AND l.hidden_at IS NULL
                """,
                (wanted,),
            )
            rows = {int(r["id"]): r for r in await cur.fetchall()}
        cards = []
        for listing_id in wanted:
            r = rows.get(listing_id)
            if r is None:
                continue
            facts = photos.ListingFacts(
                in_band=r["in_band"], sqft=r["sqft"], beds=r["beds"], baths=r["baths"]
            )
            summary, _ = await photo_summary(conn, facts, listing_id, config, now)
            cover = summary.get("cover") or {}
            cards.append(
                {
                    "id": listing_id,
                    "address": r["address_line"],
                    "city": r["city"],
                    "price": r["list_price"],
                    "beds": r["beds"],
                    "baths": float(r["baths"]) if r["baths"] is not None else None,
                    "sqft": r["sqft"],
                    "status": r["status"],
                    "lat": float(r["lat"]) if r["lat"] is not None else None,
                    "lon": float(r["lon"]) if r["lon"] is not None else None,
                    "thumb": cover.get("medium"),
                }
            )
    return scrub({"cards": cards})


@router.get("/listings/{listing_id}")
async def listing_detail(listing_id: int, request: Request) -> dict:
    """Return one visible listing with its detail data, events, portal links and photo summary."""
    detail_cols = ", ".join(f"'{f}', d.{f}" for f in DETAIL_FIELDS)
    sql = f"""
        SELECT l.id, ST_Y(l.geom::geometry) AS lat, ST_X(l.geom::geometry) AS lon,
               l.in_band AS f_in_band, l.sqft AS f_sqft, l.beds AS f_beds, l.baths AS f_baths,
               {_props_sql(LISTING_FIELDS + LISTING_DETAIL_FIELDS)} AS properties,
               CASE WHEN d.listing_id IS NULL THEN NULL ELSE json_build_object({detail_cols}) END AS detail
          FROM core.listing l
          JOIN core.source s ON s.id = l.source_id
          LEFT JOIN core.listing_detail d ON d.listing_id = l.id
         WHERE l.id = %s AND l.hidden_at IS NULL
    """  # noqa: S608 - each name in the text is a module constant. Values are bound.
    config = photos.proxy_config(request)
    async with get_pools(request).app.connection() as conn:
        async with conn.cursor(row_factory=dict_row) as cur:
            await cur.execute(sql, (listing_id,))
            row = await cur.fetchone()
            if row is None:
                raise HTTPException(status.HTTP_404_NOT_FOUND, "The listing does not exist.")
            await cur.execute(
                """
                SELECT e.at, e.kind, e.price, e.status, s.slug AS source
                  FROM core.listing_event e JOIN core.source s ON s.id = e.source_id
                 WHERE e.listing_id = %s ORDER BY e.at DESC LIMIT 200
                """,
                (listing_id,),
            )
            events = await cur.fetchall()
            await cur.execute(
                """
                SELECT e.scheme, e.external_id, e.portal_path, z.subtype
                  FROM core.listing_external_id e
                  LEFT JOIN core.listing_zillow z
                    ON e.scheme = 'zillow' AND z.zpid = e.external_id AND z.listing_id = e.listing_id
                 WHERE e.listing_id = %s
                 -- Z-02: the active Zillow row first, then the row of the last sweep.
                 ORDER BY e.scheme, (z.marketing_status = 'active') DESC NULLS LAST,
                          z.last_seen_at DESC NULLS LAST, e.external_id
                """,
                (listing_id,),
            )
            ids = await cur.fetchall()
        facts = photos.ListingFacts(
            in_band=row["f_in_band"], sqft=row["f_sqft"], beds=row["f_beds"], baths=row["f_baths"]
        )
        summary, signer = await photo_summary(conn, facts, listing_id, config, datetime.now(UTC))
    result = {
        "id": row["id"],
        "lat": row["lat"],
        "lon": row["lon"],
        **row["properties"],
        "detail": row["detail"],
        "portal_links": portal_links(ids, row["properties"]),
        "zillow_subtype": zillow_subtype(ids),
        "photos": summary,
        "events": events,
    }
    return scrub(result, signer=signer)
