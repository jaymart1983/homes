"""API of the candidate inbox, the research tab and Settings > AI agents (work package AG-9).

Sources: PLAN.md section 13.7 (row AG-9), subsystem-ai-agents.md section 8.

Routes:
- GET  /api/candidates                                    One inbox list: new, weak, favorite, not_for_us.
- GET  /api/candidates/counts                             Row count of each list (the tab badge).
- POST /api/candidates/state                              Decision on one candidate or weak match.
- PUT  /api/findings/{finding_id}/feedback                "Wrong" toggle of one chip.
- PUT  /api/research-reports/{report_id}/feedback         "Wrong" toggle of one report item.
- GET  /api/listings/{listing_id}/research                Research tab: status, report, versions.
- POST /api/listings/{listing_id}/research                "Research again": queue one research job.
- GET  /api/listings/{listing_id}/photo-keys              Photo keys with the position now (evidence gallery).
- GET  /api/agents/status                                 Settings > AI agents.

Rules:
- Each route needs a full session. Each change route needs the CSRF token and the app Origin.
- No route sends a request. Each response goes through the output filter (E-8).
- No response holds a source photo URL. The cover photo is a signed proxy URL, and only for a listing
  that passes the setting listings.detail_filter.
- The service rules are in scout/scout/core/candidates.py.
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import UTC, datetime
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, HTTPException, Path, Query, Request, status
from fastapi.encoders import jsonable_encoder
from pydantic import BaseModel, ConfigDict, Field, StrictBool

from scout.api import photos
from scout.api.output_filter import scrub
from scout.auth.deps import check_change, get_pools, require_user
from scout.auth.sessions import SessionInfo
from scout.core import candidates as cand

router = APIRouter(
    prefix="/api", tags=["candidates"], dependencies=[Depends(require_user), Depends(check_change)]
)

User = Annotated[SessionInfo, Depends(require_user)]
RowId = Annotated[int, Path(ge=1, le=2**62)]
BodyId = Annotated[int, Field(ge=1, le=2**62, strict=True)]


class StateBody(BaseModel):
    model_config = ConfigDict(extra="forbid")

    listing_id: BodyId
    saved_search_id: BodyId
    state: Literal["new", "favorite", "not_for_us"]


class FindingFeedbackBody(BaseModel):
    model_config = ConfigDict(extra="forbid")

    wrong: StrictBool
    note: Annotated[str, Field(max_length=500)] | None = None


class ItemFeedbackBody(FindingFeedbackBody):
    item_key: Annotated[str, Field(pattern=r"^[A-Za-z0-9_.:-]{1,80}$")]


def _out(value: Any) -> Any:
    return scrub(jsonable_encoder(value))


def _error(exc: cand.CandidateError) -> HTTPException:
    if isinstance(exc, cand.CandidateNotFound):
        return HTTPException(status.HTTP_404_NOT_FOUND, str(exc))
    return HTTPException(status.HTTP_409_CONFLICT, str(exc))


async def _cover_signer(conn: Any, request: Request, now: datetime) -> cand.CoverSigner | None:
    """Return the signer of the cover photos, or None when the app signs no photo URL."""
    config = photos.proxy_config(request)
    flt = await photos.load_detail_filter(conn)
    if config.key is None or flt is None:
        return None
    key, origin, expiry = config.key, config.origin, photos.expiry_for(now)

    def sign(row: Mapping[str, Any], url: str) -> str | None:
        facts = photos.ListingFacts(
            in_band=bool(row["in_band"]), sqft=row["sqft"], beds=row["beds"], baths=row["baths"]
        )
        if photos.check_filter(facts, flt) is not None:
            return None
        return photos.proxy_url(key, "m", url, expiry, origin)

    return sign


@router.get("/candidates")
async def get_candidates(
    request: Request,
    user: User,
    which: Annotated[Literal["new", "weak", "favorite", "not_for_us"], Query(alias="list")] = "new",
    flt: Annotated[Literal["all", "verified", "screen_only", "not_shown"], Query(alias="filter")] = "all",
    search_id: Annotated[int | None, Query(ge=1, le=2**62)] = None,
    cursor: Annotated[str | None, Query(max_length=400)] = None,
    limit: Annotated[int, Query(ge=1, le=cand.MAX_ROWS)] = cand.DEFAULT_ROWS,
) -> dict:
    """Return one list of the candidate inbox."""
    now = datetime.now(UTC)
    async with get_pools(request).app.connection() as conn:
        try:
            out = await cand.list_inbox(
                conn,
                user_id=user.user_id,
                which=which,
                flt=flt,
                search_id=search_id,
                cursor=cursor,
                limit=limit,
                sign_cover=await _cover_signer(conn, request, now),
                now=now,
            )
        except cand.CandidateError as exc:
            raise _error(exc) from None
    return _out(out)


@router.get("/candidates/counts")
async def get_candidate_counts(request: Request) -> dict:
    """Return the row count of each list."""
    async with get_pools(request).app.connection() as conn:
        return {"counts": await cand.inbox_counts(conn)}


@router.post("/candidates/state")
async def post_candidate_state(body: StateBody, request: Request, user: User) -> dict:
    """Write the decision of the caller: the candidate state and the caller's own mark."""
    async with get_pools(request).app.connection() as conn:
        try:
            out = await cand.set_candidate_state(
                conn,
                user_id=user.user_id,
                listing_id=body.listing_id,
                saved_search_id=body.saved_search_id,
                state=body.state,
                route="POST /api/candidates/state",
            )
        except cand.CandidateError as exc:
            raise _error(exc) from None
    return _out(out)


@router.put("/findings/{finding_id}/feedback")
async def put_finding_feedback(
    finding_id: RowId, body: FindingFeedbackBody, request: Request, user: User
) -> dict:
    """Set or clear the caller's "Wrong" mark on one finding."""
    async with get_pools(request).app.connection() as conn:
        try:
            out = await cand.set_feedback(
                conn, user_id=user.user_id, wrong=body.wrong, finding_id=finding_id, note=body.note
            )
        except cand.CandidateError as exc:
            raise _error(exc) from None
    return _out(out)


@router.put("/research-reports/{report_id}/feedback")
async def put_item_feedback(report_id: RowId, body: ItemFeedbackBody, request: Request, user: User) -> dict:
    """Set or clear the caller's "Wrong" mark on one item of one research report."""
    async with get_pools(request).app.connection() as conn:
        try:
            out = await cand.set_feedback(
                conn,
                user_id=user.user_id,
                wrong=body.wrong,
                report_id=report_id,
                item_key=body.item_key,
                note=body.note,
            )
        except cand.CandidateError as exc:
            raise _error(exc) from None
    return _out(out)


@router.get("/listings/{listing_id}/research")
async def get_research(
    listing_id: RowId,
    request: Request,
    user: User,
    report_id: Annotated[int | None, Query(ge=1, le=2**62)] = None,
) -> dict:
    """Return the research status and the report of one listing (the newest, or one version)."""
    async with get_pools(request).app.connection() as conn:
        try:
            out = await cand.research_view(
                conn, user_id=user.user_id, listing_id=listing_id, report_id=report_id
            )
        except cand.CandidateError as exc:
            raise _error(exc) from None
    return _out(out)


@router.post("/listings/{listing_id}/research")
async def post_research(listing_id: RowId, request: Request, user: User) -> dict:
    """Queue one research job for the listing. An open job for the listing is used again."""
    async with get_pools(request).app.connection() as conn:
        try:
            out = await cand.request_research(conn, user_id=user.user_id, listing_id=listing_id)
        except cand.CandidateError as exc:
            raise _error(exc) from None
    return _out(out)


@router.get("/listings/{listing_id}/photo-keys")
async def get_photo_keys(listing_id: RowId, request: Request) -> dict:
    """Return the photo keys of one listing with the position now. The answer has no URL."""
    async with get_pools(request).app.connection() as conn:
        out = await cand.photo_keys(conn, listing_id)
    if out is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "The listing does not exist.")
    return _out(out)


@router.get("/agents/status")
async def get_agent_status(request: Request) -> dict:
    """Return the queue, the last runs and the wrong share of each criterion."""
    async with get_pools(request).app.connection() as conn:
        return _out(await cand.agent_status(conn))
