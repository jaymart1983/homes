"""Area report API of the listing panel (work package AI-8a, subsystem-area-intel.md sections 3.1 and 8.2).

Routes:
- POST /api/listings/{id}/area-report              the "Get area report" or "Refresh" button. It writes one
                                                   core.listing_report row and queues one job.
- GET  /api/listings/{id}/area-report              the newest report and the newest stored (finished) report,
                                                   each with the source list and the items, and the limits.
                                                   ?stored={rid} selects one finished report as the stored
                                                   report. The panel sends the report of a POST answer with
                                                   created=false, because that report can be an older one.
- GET  /api/listings/{id}/area-report/{rid}/features  GeoJSON: listing point, parcel polygon and items.
- GET  /api/listings/{id}/area-report/{rid}/detail    Parcel data, official attributes and links (AI-8b).

Rules:
- Each route needs a full session. The POST needs the CSRF token and the app origin.
- No route sends an outbound request. Only the worker sends the requests of a report.
- The limits are in scout.core.area_reports: 20 reports each day for all users, 1 refresh in 24 hours for
  each listing, no request during the global pause. A refused request gets HTTP 429 (limit) or 503 (pause).
- A link in a report is text for a person to tap. The server never fetches it.
"""

from __future__ import annotations

from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, HTTPException, Path, Query, Request, Response, status
from fastapi.encoders import jsonable_encoder
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field, field_validator

from scout.api.output_filter import scrub
from scout.api.read import GEOJSON_MEDIA_TYPE, etag_response
from scout.auth.deps import check_change, get_pools, require_user
from scout.auth.sessions import SessionInfo
from scout.core import area_report_detail
from scout.core import area_reports as ar

ListingId = Annotated[int, Path(ge=1, le=2**63 - 1)]
ReportId = Annotated[int, Path(ge=1, le=2**63 - 1)]
StoredId = Annotated[int | None, Query(alias="stored", ge=1, le=2**63 - 1)]
SessionDep = Annotated[SessionInfo, Depends(require_user)]

router = APIRouter(
    prefix="/api", tags=["area-report"], dependencies=[Depends(require_user), Depends(check_change)]
)

REFUSED_STATUS = {
    "daily_limit": status.HTTP_429_TOO_MANY_REQUESTS,
    "refresh_limit": status.HTTP_429_TOO_MANY_REQUESTS,
    "global_pause": status.HTTP_503_SERVICE_UNAVAILABLE,
}


class ReportRequest(BaseModel):
    """Body of the button. parts are the check boxes. "activity" adds "plan" (Activity nearby)."""

    model_config = ConfigDict(extra="forbid")

    parts: Annotated[
        list[Literal["house_permit", "activity", "plan", "parcel"]], Field(min_length=1, max_length=4)
    ] = Field(default_factory=lambda: list(ar.FULL_PARTS))
    radius_mi: float = 1.0
    refresh: bool = False

    @field_validator("radius_mi")
    @classmethod
    def _radius(cls, value: float) -> float:
        ar.radius_m_of(value)
        return float(value)


async def report_view(
    conn: Any, row: dict[str, Any] | None, *, with_items: bool = True
) -> dict[str, Any] | None:
    """Return one report with its source list and, for a finished report, its items."""
    if row is None:
        return None
    out = dict(row)
    out["radius_mi"] = ar.radius_mi(row["radius_m"])
    out["sources"] = await ar.report_sources(conn, row["report_id"])
    if with_items and row["state"] in ar.FINISHED_STATES:
        out["items"] = await ar.report_items(conn, row["report_id"])
        out["item_total"] = await ar.item_count(conn, row["report_id"])
    else:
        out["items"] = []
        out["item_total"] = 0
    return out


async def _limits(conn: Any, listing_id: int) -> dict[str, Any]:
    used = await ar.day_count(conn)
    return {
        "daily_limit": ar.DAILY_LIMIT,
        "used_today": used,
        "remaining_today": max(0, ar.DAILY_LIMIT - used),
        "refresh_available_at": await ar.refresh_available_at(conn, listing_id),
    }


@router.post("/listings/{listing_id}/area-report", status_code=status.HTTP_202_ACCEPTED)
async def post_area_report(
    listing_id: ListingId, request: Request, session: SessionDep, body: ReportRequest | None = None
) -> Response:
    """Request an area report for one listing. The worker runs it. This route sends no outbound request."""
    body = body or ReportRequest()
    async with get_pools(request).app.connection() as conn:
        try:
            result = await ar.request_report(
                conn,
                listing_id=listing_id,
                parts=body.parts,
                radius_m=ar.radius_m_of(body.radius_mi),
                trigger="refresh" if body.refresh else "button",
                requested_by=f"user:{session.user_id}",
            )
        except ar.ListingMissing as exc:
            raise HTTPException(status.HTTP_404_NOT_FOUND, str(exc)) from None
        except ar.AreaReportError as exc:
            raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, str(exc)) from None
        row = await ar.report_row(conn, result.report_id)
        view = await report_view(conn, row, with_items=False)
        limits = await _limits(conn, listing_id)
    payload = {"created": result.created, "report": view, "limits": limits}
    if result.refused:
        code = REFUSED_STATUS.get(result.refused_reason or "", status.HTTP_429_TOO_MANY_REQUESTS)
        payload["detail"] = result.message
        return JSONResponse(scrub(_jsonable(payload)), status_code=code)
    code = status.HTTP_202_ACCEPTED if result.created else status.HTTP_200_OK
    return JSONResponse(scrub(_jsonable(payload)), status_code=code)


@router.get("/listings/{listing_id}/area-report")
async def get_area_report(
    listing_id: ListingId, request: Request, stored_id: StoredId = None
) -> dict[str, Any]:
    """Return the newest report (any state but refused), the stored report and the limits.

    The stored report is the newest finished report. With ?stored={rid} it is that report, when the report
    is a finished report of this listing. A fresh older report can cover a request (rule 5 of
    scout.core.area_reports). Then the POST returns that report, and the panel asks for it here.
    """
    async with get_pools(request).app.connection() as conn:
        cur = await conn.execute(
            "SELECT 1 FROM core.listing WHERE id = %s AND hidden_at IS NULL", (listing_id,)
        )
        if await cur.fetchone() is None:
            raise HTTPException(status.HTTP_404_NOT_FOUND, f"The listing {listing_id} does not exist.")
        states = (*ar.OPEN_STATES, *ar.FINISHED_STATES, "error")
        current = await ar.latest_report(conn, listing_id, states=states)
        stored = None
        if stored_id is not None:
            row = await ar.report_row(conn, stored_id)
            if row is not None and row["listing_id"] == listing_id and row["state"] in ar.FINISHED_STATES:
                stored = row
        if stored is None:
            stored = await ar.latest_report(conn, listing_id, states=ar.FINISHED_STATES)
        same = current is not None and stored is not None and current["report_id"] == stored["report_id"]
        stored_view = await report_view(conn, stored)
        current_view = stored_view if same else await report_view(conn, current, with_items=False)
        limits = await _limits(conn, listing_id)
    return scrub(_jsonable({"current": current_view, "stored": stored_view, "limits": limits}))


@router.get("/listings/{listing_id}/area-report/{report_id}/features")
async def get_area_report_features(listing_id: ListingId, report_id: ReportId, request: Request) -> Response:
    """Return the map features of one report as GeoJSON."""
    async with get_pools(request).app.connection() as conn:
        row = await ar.report_row(conn, report_id)
        if row is None or row["listing_id"] != listing_id:
            raise HTTPException(status.HTTP_404_NOT_FOUND, f"The report {report_id} does not exist.")
        collection = await ar.report_features(conn, row)
    return etag_response(request, collection, GEOJSON_MEDIA_TYPE)


@router.get("/listings/{listing_id}/area-report/{report_id}/detail")
async def get_area_report_detail(
    listing_id: ListingId, report_id: ReportId, request: Request
) -> dict[str, Any]:
    """Return the parcel data, the official attributes and the links of one report (AI-8b)."""
    async with get_pools(request).app.connection() as conn:
        row = await ar.report_row(conn, report_id)
        if row is None or row["listing_id"] != listing_id:
            raise HTTPException(status.HTTP_404_NOT_FOUND, f"The report {report_id} does not exist.")
        data = await area_report_detail.report_detail(conn, row)
    return scrub(_jsonable(data))


def _jsonable(value: Any) -> Any:
    """Return the value with dates, times and decimals as JSON types."""
    return jsonable_encoder(value)
