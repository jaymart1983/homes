"""Photo lists of the AiR cloud research runs: GET /agent/air/{token}/{listing_id}.

The cloud task "Scout AiR research" downloads the photos of each run listing with the script
scout-agents/tools/fetch_air_photos.py. The script reads the photo list of one listing from this route.
Then it downloads the photos from the photo Worker (img.scoutguide.net, agent URLs).

- token is the manifest token of the claim (scout.core.agent_rules.manifest_token). get_air_research_run
  gives the base URL https://<app host>/agent/air/<token>.
  The token hash is jobs.agent_run.manifest_token_hash.
- The route accepts only an open air_research claim with a live lease, and only a listing of its AiR run.
  A paused agent stack gets "paused". Each refusal is the error object of the agent contract.
- The listing must pass listings.detail_filter. Else the photo list is empty and filter_passes is false.
- The URLs expire after 6 hours. The route never returns a portal URL (output filter L11).
- One claim can read MAX_PAGES photo lists (jobs.agent_run.photo_page_downloads).
"""

from __future__ import annotations

import logging
from datetime import UTC, datetime
from typing import Any

from fastapi import APIRouter, Request
from psycopg.rows import dict_row
from starlette.responses import Response

from scout.api import agent_manifest as am
from scout.api import photos
from scout.auth.deps import get_pools
from scout.core import agent_rules as rules
from scout.jobs.agents_fire import KIND_AIR, read_agents_paused
from scout.mcp.output_filter import OutputFilterError
from scout.mcp.tools.agent_common import clean_output

log = logging.getLogger("scout.agent_air_photos")

MAX_PAGES = 1500
PATH = "/agent/air"

router = APIRouter(tags=["agent"])


def base_url(origin: str, manifest_token: str) -> str:
    """Return the base URL of the photo lists of one claim. The script adds /<listing_id>."""
    return f"{origin.rstrip('/')}{PATH}/{manifest_token}"


async def _load(conn: Any, token: str, listing_id: int, now: datetime) -> dict[str, Any]:
    async with conn.cursor(row_factory=dict_row) as cur:
        await cur.execute(
            """
            SELECT r.id AS run_id, r.finished_at, r.photo_page_downloads, j.kind, j.state, j.lease_until,
                   j.air_run_id
              FROM jobs.agent_run r
              JOIN jobs.agent_job j ON j.id = r.job_id
             WHERE r.manifest_token_hash = %s
               FOR UPDATE OF r
            """,
            (rules.token_hash(token),),
        )
        run = await cur.fetchone()
        if (
            run is None
            or run["finished_at"] is not None
            or run["state"] != "claimed"
            or run["lease_until"] is None
            or run["lease_until"] <= now
        ):
            raise am.ManifestRefusal(403, "lease_expired", am._EXPIRED)
        if run["kind"] != KIND_AIR or run["air_run_id"] is None:
            raise am.ManifestRefusal(403, "wrong_kind", "This route needs an air_research claim.")
        if await read_agents_paused(conn):
            raise am.ManifestRefusal(403, "paused", "The owner paused the agents. The server gives no list.")
        if run["photo_page_downloads"] >= MAX_PAGES:
            raise am.ManifestRefusal(403, "limit_reached", f"The claim read {MAX_PAGES} photo lists.")
        await cur.execute(
            "SELECT 1 FROM core.air_run_item WHERE run_id = %s AND listing_id = %s",
            (run["air_run_id"], listing_id),
        )
        if await cur.fetchone() is None:
            raise am.ManifestRefusal(403, "not_in_claim", am._NOT_IN_CLAIM)
    return dict(run)


@router.get(PATH + "/{token}/{listing}", include_in_schema=False)
async def get_air_photo_list(token: str, listing: str, request: Request) -> Response:
    """Return the photo list of one listing of an AiR cloud run, or 403 with an error object."""
    now = am.utcnow()
    try:
        if not am.MANIFEST_TOKEN_RE.fullmatch(token):
            raise am.ManifestRefusal(403, "lease_expired", am._EXPIRED)
        listing_id = am.parse_listing_part(listing)
        if listing_id is None:
            raise am.ManifestRefusal(403, "not_in_claim", am._NOT_IN_CLAIM)
        config = photos.proxy_config(request)
        async with get_pools(request).app.connection() as conn, conn.transaction():
            run = await _load(conn, token, listing_id, now)
            flt = await photos.load_detail_filter(conn)
            passes = await am.passes_detail_filter(conn, listing_id, flt)
            expiry = int((now + rules.PHOTO_URL_TTL).timestamp())
            items = await am.signed_photos(conn, listing_id, config, expiry) if passes else []
            body = clean_output(
                {
                    "listing_id": listing_id,
                    "filter_passes": passes,
                    "proxy_ready": config.ready,
                    "expires_at": datetime.fromtimestamp(expiry, UTC).isoformat(),
                    "photos": items,
                }
            )
            await conn.execute(
                "UPDATE jobs.agent_run SET photo_page_downloads = photo_page_downloads + 1 WHERE id = %s",
                (run["run_id"],),
            )
    except am.ManifestRefusal as refusal:
        log.info("The AiR photo route refused a request with the code %s.", refusal.code)
        return am._json(refusal.status, am.encode(refusal.body()))
    except OutputFilterError:
        log.error("The AiR photo list failed the output filter. The route sent no list.")
        return am._json(
            500,
            am.encode(rules.error_object("validation_failed", "The photo list failed the output filter.")),
        )
    return am._json(200, am.encode(body))
