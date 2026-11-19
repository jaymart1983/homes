"""Saved Areas API of the map (AIR-PLAN section 3.3, stream S5).

Routes:
- GET    /api/saved-areas                    each area: id, name, bounds, geometry, source, listing_count,
                                             created_by.
- POST   /api/saved-areas                    {name, bounds:[w,s,e,n]} or {name, geometry:<GeoJSON Polygon>}.
                                             201 with the area. 409 when the name exists.
- PATCH  /api/saved-areas/{id}               {name?, bounds? | geometry?}. The changed area.
- DELETE /api/saved-areas/{id}               204. The area gets deleted_at (soft delete).
- GET    /api/saved-areas/{id}/listing-ids   {ids:[...]}: the visible listings inside the area.
- POST   /api/saved-areas/coverage          {bounds} or {geometry}: what a new area adds to the data pulls
                                             (state, searches_per_day). It saves nothing.

Rules:
- Each route needs a full session. A POST, PATCH or DELETE needs the CSRF token and the app origin.
- Both persons see and change each area.
- scout.api.extensions includes this router. No other registration is necessary.
"""

from __future__ import annotations

from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException, Path, Response, status
from pydantic import BaseModel, ConfigDict, Field

from scout.api.db import Pools
from scout.api.output_filter import scrub
from scout.auth.deps import check_change, get_pools, require_user
from scout.auth.sessions import SessionInfo
from scout.core import saved_areas as sa

PoolsDep = Annotated[Pools, Depends(get_pools)]
SessionDep = Annotated[SessionInfo, Depends(require_user)]
AreaId = Annotated[int, Path(ge=1, le=2**63 - 1)]

router = APIRouter(
    prefix="/api", tags=["saved-areas"], dependencies=[Depends(require_user), Depends(check_change)]
)

Bounds = Annotated[list[float], Field(min_length=4, max_length=4)]


class Polygon(BaseModel):
    """A GeoJSON Polygon with one ring."""

    model_config = ConfigDict(extra="ignore")

    type: str
    coordinates: Annotated[list[list[list[float]]], Field(min_length=1, max_length=1)]


class AreaIn(BaseModel):
    """Body of a new area."""

    model_config = ConfigDict(extra="forbid")

    name: Annotated[str, Field(min_length=1, max_length=200)]
    bounds: Bounds | None = None
    geometry: Polygon | None = None


class AreaPatch(BaseModel):
    """Body of an area change. Each field is optional."""

    model_config = ConfigDict(extra="forbid")

    name: Annotated[str, Field(min_length=1, max_length=200)] | None = None
    bounds: Bounds | None = None
    geometry: Polygon | None = None


def _fail(exc: sa.SavedAreaError) -> HTTPException:
    if isinstance(exc, sa.AreaNotFound):
        return HTTPException(status.HTTP_404_NOT_FOUND, str(exc))
    if isinstance(exc, sa.DuplicateName):
        return HTTPException(status.HTTP_409_CONFLICT, str(exc))
    return HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, str(exc))


def _geometry(p: Polygon | None) -> dict[str, Any] | None:
    return None if p is None else p.model_dump()


@router.get("/saved-areas")
async def list_saved_areas(pools: PoolsDep) -> dict[str, Any]:
    """Return each saved area in dropdown order."""
    async with pools.app.connection() as conn:
        return scrub({"areas": await sa.list_areas(conn)})


@router.post("/saved-areas", status_code=status.HTTP_201_CREATED)
async def create_saved_area(body: AreaIn, session: SessionDep, pools: PoolsDep) -> dict[str, Any]:
    """Save a map view or a drawn polygon with a name."""
    async with pools.app.connection() as conn:
        try:
            area = await sa.create_area(
                conn,
                name=body.name,
                user_id=session.user_id,
                bounds=body.bounds,
                geometry=_geometry(body.geometry),
            )
        except sa.SavedAreaError as exc:
            raise _fail(exc) from None
    return scrub(area)


@router.patch("/saved-areas/{area_id}")
async def update_saved_area(area_id: AreaId, body: AreaPatch, pools: PoolsDep) -> dict[str, Any]:
    """Rename an area or change its shape."""
    async with pools.app.connection() as conn:
        try:
            area = await sa.update_area(
                conn, area_id, name=body.name, bounds=body.bounds, geometry=_geometry(body.geometry)
            )
        except sa.SavedAreaError as exc:
            raise _fail(exc) from None
    return scrub(area)


@router.delete("/saved-areas/{area_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_saved_area(area_id: AreaId, pools: PoolsDep) -> Response:
    """Delete an area (soft delete)."""
    async with pools.app.connection() as conn:
        try:
            await sa.delete_area(conn, area_id)
        except sa.SavedAreaError as exc:
            raise _fail(exc) from None
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.get("/saved-areas/{area_id}/listing-ids")
async def saved_area_listing_ids(area_id: AreaId, pools: PoolsDep) -> dict[str, Any]:
    """Return the ids of the visible listings inside the area."""
    async with pools.app.connection() as conn:
        if await sa.get_area(conn, area_id) is None:
            raise HTTPException(status.HTTP_404_NOT_FOUND, "The saved area does not exist.")
        return {"ids": await sa.listing_ids(conn, area_id)}


class ShapeIn(BaseModel):
    """Body of a coverage preview: the shape of a new area."""

    model_config = ConfigDict(extra="forbid")

    bounds: Bounds | None = None
    geometry: Polygon | None = None


@router.post("/saved-areas/coverage")
async def saved_area_coverage(body: ShapeIn, pools: PoolsDep) -> dict[str, Any]:
    """Return what a new area adds to the data pulls: the state and the searches a day. It saves nothing."""
    async with pools.app.connection() as conn:
        try:
            return await sa.coverage_preview(conn, bounds=body.bounds, geometry=_geometry(body.geometry))
        except sa.SavedAreaError as exc:
            raise _fail(exc) from None
