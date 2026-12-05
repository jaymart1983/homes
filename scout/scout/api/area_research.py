"""API of the free-text area research (work package OPT-RESEARCH, PLAN.md section 13.9).

The part is optional. The setting optional.area_research turns it on. The value after install is false.

Routes:
- GET  /api/area-research/config              The switch, the limits and the area list.
- PUT  /api/area-research/config              Turn the part on or off. Only the admin can do this.
- GET  /api/area-research                     The newest requests of both persons.
- POST /api/area-research                     Queue one area research job for one question.
- GET  /api/area-research/{request_id}        One request with its status and its report.
- POST /api/area-research/{request_id}/cancel Cancel a request whose job is still queued.

Rules:
- Each route needs a full session. Each change route needs the CSRF token and the app Origin.
- No route sends a request. The route POST /api/area-research writes one job row. Only the worker fires
  the cloud task, and only with the text job:<id>.
- With the switch off, POST /api/area-research returns 409 and writes no row. The read routes still
  show the stored reports.
- No tool on /mcp calls this service (owner MCP decision of 2026-11-14).
- Each response goes through the output filter (E-8).
- The service rules are in scout/scout/core/area_research.py.
"""

from __future__ import annotations

from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException, Path, Request, status
from fastapi.encoders import jsonable_encoder
from pydantic import BaseModel, ConfigDict, Field, StrictBool

from scout.api.output_filter import scrub
from scout.auth.deps import check_change, get_pools, require_admin, require_user
from scout.auth.sessions import SessionInfo
from scout.core import area_research as ar

router = APIRouter(
    prefix="/api", tags=["area-research"], dependencies=[Depends(require_user), Depends(check_change)]
)

User = Annotated[SessionInfo, Depends(require_user)]
RowId = Annotated[int, Path(ge=1, le=2**62)]

_STATUS = {
    "off": status.HTTP_409_CONFLICT,
    "busy": status.HTTP_409_CONFLICT,
    "not_cancellable": status.HTTP_409_CONFLICT,
    "not_found": status.HTTP_404_NOT_FOUND,
    "validation": 422,
    "limit": status.HTTP_429_TOO_MANY_REQUESTS,
}


class SwitchBody(BaseModel):
    model_config = ConfigDict(extra="forbid")

    enabled: StrictBool


class RequestBody(BaseModel):
    model_config = ConfigDict(extra="forbid")

    # The service applies the exact rules. The limit here only stops a very large body.
    question: Annotated[str, Field(min_length=1, max_length=4000)]
    area_id: Annotated[int, Field(ge=1, le=2**31 - 1, strict=True)] | None = None


def _out(value: Any) -> Any:
    return scrub(jsonable_encoder(value))


def _error(exc: ar.AreaResearchError) -> HTTPException:
    return HTTPException(_STATUS[exc.code], exc.message)


@router.get("/area-research/config")
async def get_config(request: Request) -> dict:
    """Return the switch, the limits and the areas that a request can name."""
    async with get_pools(request).app.connection() as conn:
        return _out(await ar.config(conn))


@router.put("/area-research/config")
async def put_config(
    request: Request, body: SwitchBody, admin: Annotated[SessionInfo, Depends(require_admin)]
) -> dict:
    """Turn the area research on or off. Only the admin can do this."""
    async with get_pools(request).app.connection() as conn:
        enabled = await ar.set_switch(conn, user_id=admin.user_id, enabled=body.enabled)
    return {"enabled": enabled}


@router.get("/area-research")
async def get_requests(request: Request, user: User) -> dict:
    """Return the newest requests with the status of each one."""
    async with get_pools(request).app.connection() as conn:
        return _out({"requests": await ar.list_requests(conn, user_id=user.user_id)})


@router.post("/area-research", status_code=status.HTTP_201_CREATED)
async def post_request(body: RequestBody, request: Request, user: User) -> dict:
    """Queue one area research job. The worker fires it. This route sends no request."""
    async with get_pools(request).app.connection() as conn:
        try:
            out = await ar.request_area_research(
                conn, user_id=user.user_id, question=body.question, area_id=body.area_id
            )
        except ar.AreaResearchError as exc:
            raise _error(exc) from None
    out["mine"] = True
    return _out(out)


@router.get("/area-research/{request_id}")
async def get_request(request_id: RowId, request: Request, user: User) -> dict:
    """Return one request with its status and its report."""
    async with get_pools(request).app.connection() as conn:
        try:
            return _out(await ar.get_request(conn, request_id, user_id=user.user_id))
        except ar.AreaResearchError as exc:
            raise _error(exc) from None


@router.post("/area-research/{request_id}/cancel")
async def post_cancel(request_id: RowId, request: Request, user: User) -> dict:
    """Cancel a request whose job is still queued."""
    async with get_pools(request).app.connection() as conn:
        try:
            return _out(await ar.cancel_request(conn, user_id=user.user_id, request_id=request_id))
        except ar.AreaResearchError as exc:
            raise _error(exc) from None
