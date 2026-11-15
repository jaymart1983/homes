"""Run manifest of the cloud agents: GET /agent/m/<token> (work package AG-5).

Sources: subsystem-ai-agents.md sections 4.3 and 10.1, PLAN.md section 13.7 row AG-5,
scout/contracts/agent/manifest.schema.json (AG-0).

Rules:
- The route has no session. The manifest token is the only credential. start_agent_job makes the token
  from the claim token (scout.core.agent_rules.manifest_token). Scout stores only its SHA-256 hash in
  jobs.agent_run.manifest_token_hash.
- The token works only while the run is open, the job is claimed and the lease is live. It works for
  10 downloads. Each refusal has the status 403 and an error object of the agent contract.
  A refused request does not count as a download.
- GET /agent/m/<token>/<listing_id> gives the listing manifest: the same manifest with only one listing
  of the claim and its full photo list. It has its own limit of 80 downloads for each run
  (jobs.agent_run.photo_page_downloads). A used manifest token stops it too.
- The manifest holds only the listings of the claim: the listing of a favorite job, or the listings of
  the claimed screen items of a candidate run. A hidden listing is not in the manifest.
- Each photo URL is an agent URL on the photo Worker (scout.api.photos.agent_proxy_url). It expires at
  the lease end. The manifest never holds a keep URL and never holds a source URL. Thus the screen pass
  writes nothing to R2. Only a core.candidate row gives keep URLs, and only in the UI (row L10b).
- The server signs photo URLs only for a listing that passes listings.detail_filter. Another listing
  stays in the manifest with its facts and with an empty photo list.
- The photo path P-C and a missing proxy key give empty photo lists.
- The body is smaller than 1 MB. For a larger manifest, the route cuts the long photo lists to one
  common length. Each listing has photo_count: the count of signed photos before the cut. Thus the agent
  sees each cut. tools/fetch_manifest.py then downloads the listing manifest of each cut listing.
- The route sends no request. It only reads the database and signs URLs.
"""

from __future__ import annotations

import json
import logging
import re
from collections.abc import Mapping
from datetime import UTC, datetime
from typing import Any

from fastapi import APIRouter, Request
from psycopg import AsyncConnection
from psycopg.rows import dict_row
from starlette.responses import Response

from scout.api import photos
from scout.auth.deps import get_pools
from scout.core import agent_rules as rules
from scout.ingest.photo_keys import PHOTO_KEY_RE
from scout.jobs.agents_fire import read_agents_paused
from scout.mcp.output_filter import OutputFilterError
from scout.mcp.tools import agent_review
from scout.mcp.tools.agent_common import clean_output, parse_snapshot, read_photo_path

log = logging.getLogger("scout.agent_manifest")

CONTRACT_VERSION = 1
# The token is 32 bytes in base64url form with no padding.
MANIFEST_TOKEN_RE = re.compile(r"[A-Za-z0-9_-]{43}")
# Design values of section 4.3 step 2 and of the AG-5 checks.
MAX_DOWNLOADS = 10
# Limit of the listing manifest downloads of one run: 2 for each listing of a full manifest.
MAX_PHOTO_PAGES = 80
MAX_MANIFEST_BYTES = 1_000_000
# Limits of the manifest schema.
MAX_LISTINGS = 40
MAX_SEARCHES = 3
MAX_SCREEN_ITEMS = 3
MAX_PREFERENCES = 20
MAX_PHOTOS = 200
MAX_SEQ = 999
# A listing ID in the path of the listing manifest: digits with no leading zero.
LISTING_PART_RE = re.compile(r"[1-9][0-9]{0,11}")

_KEY_RE = re.compile(r"[a-z][a-z0-9_]{0,59}")
_CONTEXT_KEY_RE = re.compile(rules.CONTEXT_KEY_PATTERN)
_REASONS = ("new", "price_band", "new_photos", "new_text", "criteria_change", "manual", "backlog")
_EXPIRED = "The manifest token is not valid, or the lease ended."
_NOT_IN_CLAIM = "The listing is not a listing of the claim."


def utcnow() -> datetime:
    """Return the current time. Tests replace this function."""
    return datetime.now(UTC)


class ManifestRefusal(Exception):
    """A refused manifest request, with the HTTP status and an error code of the agent contract."""

    def __init__(self, status: int, code: str, message: str) -> None:
        super().__init__(message)
        self.status = status
        self.code = code
        self.message = message

    def body(self) -> dict[str, Any]:
        return rules.error_object(self.code, self.message)


def parse_listing_part(value: str) -> int | None:
    """Return the listing ID of a listing manifest path part. Return None for a part with a bad form."""
    return int(value) if LISTING_PART_RE.fullmatch(value) else None


def encode(value: Any) -> bytes:
    """Return the compact JSON bytes of a manifest."""
    return json.dumps(value, ensure_ascii=False, separators=(",", ":")).encode("utf-8")


def fit_manifest(manifest: Mapping[str, Any]) -> tuple[bytes, int | None]:
    """Return the manifest body under MAX_MANIFEST_BYTES and the photo cap that the fit used.

    A manifest under the limit stays as it is, and the cap is None. For a larger manifest, the function
    cuts each photo list to one common length (the cap) and keeps the first photos in seq order.
    It lowers the cap in steps until the body is small enough. Listing text and facts stay complete.
    The function does not change photo_count. Thus photo_count larger than the photo list shows the cut.
    """
    body = encode(manifest)
    if len(body) < MAX_MANIFEST_BYTES:
        return body, None
    listings = list(manifest.get("listings") or ())
    cap = max((len(x.get("photos") or ()) for x in listings), default=0)
    while cap > 0:
        cap = min(cap - 1, int(cap * 0.9))
        cut = [{**x, "photos": list(x.get("photos") or ())[:cap]} for x in listings]
        body = encode({**manifest, "listings": cut})
        if len(body) < MAX_MANIFEST_BYTES:
            return body, cap
    return body, 0


# ---------------------------------------------------------------- parts of the manifest


def _int(value: Any, low: int, high: int | None = None) -> int | None:
    if not isinstance(value, int) or isinstance(value, bool) or value < low:
        return None
    return value if high is None or value <= high else None


def clean_signals(value: Any) -> dict[str, Any]:
    """Return the code signals of one screen item in the form of the manifest schema.

    The pool builder (AG-3) writes core.screen_item.code_signals. This function drops each part that does
    not have the schema form, so that one bad row cannot break the manifest of a run.
    """
    out: dict[str, Any] = {}
    if not isinstance(value, Mapping):
        return out
    for key, signals in value.items():
        if not isinstance(key, str) or not _KEY_RE.fullmatch(key) or not isinstance(signals, Mapping):
            continue
        hits = []
        for hit in signals.get("keyword_hits") or ():
            if not isinstance(hit, Mapping):
                continue
            word, count = hit.get("word"), _int(hit.get("count"), 1)
            if isinstance(word, str) and 0 < len(word) <= 60 and count is not None:
                hits.append({"word": word, "count": count})
        keys: list[str] = []
        for photo_key in signals.get("tag_photo_keys") or ():
            if isinstance(photo_key, str) and PHOTO_KEY_RE.fullmatch(photo_key) and photo_key not in keys:
                keys.append(photo_key)
        entry: dict[str, Any] = {"keyword_hits": hits[:20], "tag_photo_keys": keys[:MAX_PHOTOS]}
        facts = signals.get("facts")
        if isinstance(facts, Mapping):
            clean = {
                k: (v[:500] if isinstance(v, str) else v)
                for k, v in facts.items()
                if isinstance(k, str)
                and _CONTEXT_KEY_RE.fullmatch(k)
                and (v is None or isinstance(v, (str, int, float, bool)))
            }
            if clean:
                entry["facts"] = clean
        out[key] = entry
    return out


async def signed_photos(
    conn: AsyncConnection, listing_id: int, config: photos.ProxyConfig, expiry: int
) -> list[dict[str, Any]]:
    """Return the photo list of one listing with agent URLs. The caller applied the detail filter.

    A photo with no key, with a seq outside the schema or with a source URL outside the source rule gets
    no entry. A photo with no large source URL gets its medium URL in both fields, because the schema
    needs both fields.
    """
    out: list[dict[str, Any]] = []
    if config.key is None:
        return out
    for row in await agent_review.listing_photos(conn, listing_id):
        key, seq = row["photo_key"], row["seq"]
        if not isinstance(key, str) or not PHOTO_KEY_RE.fullmatch(key) or _int(seq, 0, MAX_SEQ) is None:
            continue
        medium = photos.agent_proxy_url(config.key, "m", row["url_medium"], expiry, config.origin)
        if medium is None:
            continue
        large = photos.agent_proxy_url(config.key, "l", row["url_large"], expiry, config.origin)
        tag = row["room_tag"]
        out.append(
            {
                "seq": seq,
                "photo_key": key,
                "room_tag": tag[:40] if isinstance(tag, str) and tag else None,
                "medium_url": medium,
                "large_url": large or medium,
            }
        )
    return out[:MAX_PHOTOS]


async def passes_detail_filter(
    conn: AsyncConnection, listing_id: int, flt: photos.DetailFilter | None
) -> bool:
    """Return True when the listing passes listings.detail_filter. A bad filter value passes nothing."""
    if flt is None:
        return False
    async with conn.cursor(row_factory=dict_row) as cur:
        await cur.execute(
            "SELECT in_band, sqft, beds, baths FROM core.listing WHERE id = %s AND hidden_at IS NULL",
            (listing_id,),
        )
        row = await cur.fetchone()
    return row is not None and photos.check_filter(photos.ListingFacts(**row), flt) is None


async def household_preferences(conn: AsyncConnection) -> list[dict[str, Any]]:
    """Return the active preference items of the couple, the strongest first, 20 or fewer.

    The items are context for the verify step only. They are never a filter (PLAN.md section 4.5).
    """
    async with conn.cursor(row_factory=dict_row) as cur:
        await cur.execute(
            """
            SELECT id, person_user_id, topic, statement, polarity, strength
              FROM core.preference_item
             WHERE status = 'active' AND hidden_at IS NULL
             ORDER BY strength DESC, last_seen_at DESC, id
             LIMIT %s
            """,
            (MAX_PREFERENCES * 2,),
        )
        rows = await cur.fetchall()
    out = []
    for r in rows:
        statement = (r["statement"] or "").strip()
        if not statement or not _KEY_RE.fullmatch(r["topic"] or ""):
            continue
        out.append(
            {
                "id": int(r["id"]),
                "person_user_id": int(r["person_user_id"]) if r["person_user_id"] is not None else None,
                "topic": r["topic"],
                "statement": statement[:200],
                "polarity": r["polarity"],
                "strength": int(r["strength"]),
            }
        )
    return out[:MAX_PREFERENCES]


async def _screen_items(conn: AsyncConnection, run_id: int) -> dict[int, list[dict[str, Any]]]:
    """Return the claimed screen items of a run for each listing, in item order."""
    out: dict[int, list[dict[str, Any]]] = {}
    async with conn.cursor(row_factory=dict_row) as cur:
        await cur.execute(
            """
            SELECT id, listing_id, saved_search_id, reason, had_text, code_signals
              FROM core.screen_item
             WHERE run_id = %s AND state IN ('claimed', 'screened', 'verified')
             ORDER BY id
            """,
            (run_id,),
        )
        for r in await cur.fetchall():
            if r["reason"] not in _REASONS:
                continue
            out.setdefault(int(r["listing_id"]), []).append(
                {
                    "item_id": int(r["id"]),
                    "saved_search_id": int(r["saved_search_id"]),
                    "reason": r["reason"],
                    "had_text": bool(r["had_text"]),
                    "code_signals": clean_signals(r["code_signals"]),
                }
            )
    return out


async def build_manifest(
    conn: AsyncConnection,
    run: Mapping[str, Any],
    config: photos.ProxyConfig,
    now: datetime,
    only_listing: int | None = None,
) -> dict[str, Any]:
    """Return the manifest of one open run. Raise ManifestRefusal when the run has no listing.

    With only_listing, the result is the listing manifest: only that listing of the claim, with the
    searches of its screen items. Another listing gets the refusal not_in_claim.
    """
    kind = str(run["kind"])
    lease_until: datetime = run["lease_until"]
    photo_path = await read_photo_path(conn)
    searches: list[dict[str, Any]] = []
    items: dict[int, list[dict[str, Any]]] = {}
    if kind == "candidate_screen":
        items = await _screen_items(conn, int(run["run_id"]))
        snapshot = parse_snapshot(run["criteria"])
        used = sorted({s["saved_search_id"] for rows in items.values() for s in rows} & set(snapshot))
        used = used[:MAX_SEARCHES]
        searches = [
            {
                "saved_search_id": sid,
                "name": snapshot[sid].name[:80],
                "criteria_version": snapshot[sid].criteria_version,
                "criteria": [dict(c) for c in snapshot[sid].criteria][:8],
            }
            for sid in used
            if snapshot[sid].criteria
        ]
        known = {s["saved_search_id"] for s in searches}
        # An item of a search that the run does not hold has no criteria. The agent cannot screen it.
        items = {
            lid: kept[:MAX_SCREEN_ITEMS]
            for lid, rows in items.items()
            if (kept := [s for s in rows if s["saved_search_id"] in known])
        }
        listing_ids = sorted(items)[:MAX_LISTINGS]
    else:
        listing_ids = [int(run["listing_id"])] if run["listing_id"] is not None else []
    if only_listing is not None:
        if only_listing not in listing_ids:
            raise ManifestRefusal(403, "not_in_claim", _NOT_IN_CLAIM)
        listing_ids = [only_listing]
        if kind == "candidate_screen":
            own = {s["saved_search_id"] for s in items[only_listing]}
            searches = [s for s in searches if s["saved_search_id"] in own]

    flt = await photos.load_detail_filter(conn)
    with_photos = photo_path != "P-C" and config.key is not None
    expiry = int(lease_until.timestamp())
    listings: list[dict[str, Any]] = []
    for lid in listing_ids:
        data = await agent_review.listing_review_data(conn, lid)
        if data is None:
            # The listing is hidden or does not exist.
            continue
        signed: list[dict[str, Any]] = []
        if with_photos and await passes_detail_filter(conn, lid, flt):
            signed = await signed_photos(conn, lid, config, expiry)
        entry: dict[str, Any] = {
            "listing_id": lid,
            "facts": data["facts"],
            "untrusted_listing_text": data["untrusted_listing_text"],
            "history": data["history"],
            "context": {k: v for k, v in data["context"].items() if _CONTEXT_KEY_RE.fullmatch(k)},
            "photo_set": data["photo_set"],
            # The count before the size rule of fit_manifest. It shows a cut photo list.
            "photo_count": len(signed),
            "photos": signed,
        }
        if kind == "candidate_screen":
            entry["screen_items"] = items[lid]
        listings.append(entry)
    if not listings:
        if only_listing is not None:
            raise ManifestRefusal(403, "not_in_claim", _NOT_IN_CLAIM)
        raise ManifestRefusal(409, "not_claimable", "The run has no claimed listing. Claim items first.")

    manifest: dict[str, Any] = {
        "contract_version": CONTRACT_VERSION,
        "kind": kind,
        "job_id": int(run["job_id"]),
        "run_id": int(run["run_id"]),
        "lease_until": lease_until.astimezone(UTC).isoformat(),
        "generated_at": now.astimezone(UTC).isoformat(),
        "photo_path": photo_path,
        "listings": listings,
        "searches": searches,
    }
    if kind == "candidate_screen":
        preferences = await household_preferences(conn)
        if preferences:
            manifest["household_preferences"] = preferences
    return manifest


async def load_run(
    conn: AsyncConnection, token: str, now: datetime, listing_page: bool = False
) -> dict[str, Any]:
    """Find and lock the open run of a manifest token. Raise ManifestRefusal for each refusal.

    With listing_page, the function also applies the limit of the listing manifest downloads.
    """
    if not MANIFEST_TOKEN_RE.fullmatch(token):
        raise ManifestRefusal(403, "lease_expired", _EXPIRED)
    async with conn.cursor(row_factory=dict_row) as cur:
        await cur.execute(
            """
            SELECT r.id AS run_id, r.criteria, r.finished_at, r.manifest_downloads, r.photo_page_downloads,
                   j.id AS job_id, j.kind, j.state, j.listing_id, j.lease_until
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
        raise ManifestRefusal(403, "lease_expired", _EXPIRED)
    if await read_agents_paused(conn):
        raise ManifestRefusal(403, "paused", "The owner paused the agents. The server gives no manifest.")
    if run["manifest_downloads"] >= MAX_DOWNLOADS:
        raise ManifestRefusal(
            403, "limit_reached", f"The manifest token gave {MAX_DOWNLOADS} downloads. It gives no more."
        )
    if listing_page and run["photo_page_downloads"] >= MAX_PHOTO_PAGES:
        raise ManifestRefusal(
            403,
            "limit_reached",
            f"The manifest token gave {MAX_PHOTO_PAGES} listing manifests. It gives no more.",
        )
    return run


# ---------------------------------------------------------------- route

router = APIRouter(tags=["agent"])

_COUNT_SQL = {
    False: "UPDATE jobs.agent_run SET manifest_downloads = manifest_downloads + 1 WHERE id = %s",
    True: "UPDATE jobs.agent_run SET photo_page_downloads = photo_page_downloads + 1 WHERE id = %s",
}

_HEADERS = {"Cache-Control": "no-store", "X-Robots-Tag": "noindex", "Referrer-Policy": "no-referrer"}


def _json(status: int, body: bytes) -> Response:
    return Response(content=body, status_code=status, media_type="application/json", headers=_HEADERS)


@router.get("/agent/m/{token}", include_in_schema=False)
async def get_manifest(token: str, request: Request) -> Response:
    """Return the run manifest of a manifest token, or 403 with an error object."""
    return await _serve(token, None, request)


@router.get("/agent/m/{token}/{listing}", include_in_schema=False)
async def get_listing_manifest(token: str, listing: str, request: Request) -> Response:
    """Return the listing manifest of one claimed listing with its full photo list, or an error object."""
    return await _serve(token, listing, request)


async def _serve(token: str, listing: str | None, request: Request) -> Response:
    """Build, count and send a manifest. listing is None for the run manifest."""
    now = utcnow()
    page = listing is not None
    column = "photo_page_downloads" if page else "manifest_downloads"
    try:
        # A token or a listing part with a wrong form gets its refusal before each database read.
        if not MANIFEST_TOKEN_RE.fullmatch(token):
            raise ManifestRefusal(403, "lease_expired", _EXPIRED)
        only = parse_listing_part(listing) if listing is not None else None
        if page and only is None:
            raise ManifestRefusal(403, "not_in_claim", _NOT_IN_CLAIM)
        config = photos.proxy_config(request)
        async with get_pools(request).app.connection() as conn, conn.transaction():
            run = await load_run(conn, token, now, listing_page=page)
            manifest = clean_output(await build_manifest(conn, run, config, now, only_listing=only))
            body, cap = fit_manifest(manifest)
            if len(body) >= MAX_MANIFEST_BYTES:
                raise ManifestRefusal(
                    409, "limit_reached", "The manifest is larger than 1 MB. Use get_listing_for_review."
                )
            # The count is in the same transaction. A failed build does not use a download.
            await conn.execute(_COUNT_SQL[page], (run["run_id"],))
    except ManifestRefusal as refusal:
        log.info("The manifest route refused a request with the code %s.", refusal.code)
        return _json(refusal.status, encode(refusal.body()))
    except OutputFilterError:
        log.error("The manifest failed the output filter. The route sent no manifest.")
        return _json(
            500, encode(rules.error_object("validation_failed", "The manifest failed the output filter."))
        )
    if cap is not None:
        log.warning(
            "The manifest of run %d was larger than 1 MB. Each photo list has %d photos or fewer.",
            run["run_id"],
            cap,
        )
    log.info(
        "%s download %d of run %d: %d listings, %d bytes.",
        "Listing manifest" if page else "Manifest",
        run[column] + 1,
        run["run_id"],
        len(manifest["listings"]),
        len(body),
    )
    return _json(200, body)
