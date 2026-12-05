"""Amenity cluster API for the map, the listing card and the listing filter (work package AI-11b).

Routes:
- GET    /api/clusters/controls            presets ("Your rule" first), saved rules, check boxes, distances.
- POST   /api/clusters/query               one live call of the cluster function. Body: the rule values.
                                           The answer is a GeoJSON feature collection with the popup values.
- POST   /api/clusters/places              the places of one cluster with each status and its reason.
- POST   /api/clusters/rules               save a rule (member and admin).
- PUT    /api/clusters/rules/{id}          change a rule. A preset keeps its name.
- DELETE /api/clusters/rules/{id}          delete a rule. A preset cannot be deleted.
- GET    /api/clusters/listing-distances   distance from each listing to the nearest stored cluster of each
                                           intent. The web app applies the listing filter with it.
- GET    /api/listings/{id}/clusters       "inside" or the distance for each saved rule (listing card).

Rules:
- Each route needs a full session. A POST, PUT or DELETE needs the CSRF token and the app origin.
- The live query writes nothing and sends no outbound request. A query stops after QUERY_TIMEOUT_MS.
- A rule edit writes one change set and audit rows (scout.core.cluster_view).
- The MCP server has the read tool get_clusters only (PLAN.md section 13.5). It has no rule write tool.
"""

from __future__ import annotations

import json
from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException, Path, Request, Response, status
from psycopg import errors
from pydantic import BaseModel, ConfigDict, Field

from scout.api.db import Pools
from scout.api.output_filter import scrub
from scout.api.read import GEOJSON_MEDIA_TYPE, etag_response
from scout.auth.deps import check_change, get_pools, require_user
from scout.auth.sessions import SessionInfo
from scout.core import cluster_view as cv

PoolsDep = Annotated[Pools, Depends(get_pools)]
SessionDep = Annotated[SessionInfo, Depends(require_user)]
RuleId = Annotated[int, Path(ge=1, le=2**31 - 1)]
ListingId = Annotated[int, Path(ge=1, le=2**63 - 1)]

#: Design target: under 1 s for the full function. The limit stops a query that does not end.
QUERY_TIMEOUT_MS = 15_000

router = APIRouter(
    prefix="/api", tags=["clusters"], dependencies=[Depends(require_user), Depends(check_change)]
)


class PlaceIds(BaseModel):
    """Body of the place list request."""

    model_config = ConfigDict(extra="forbid")

    place_ids: Annotated[
        list[Annotated[int, Field(ge=1, le=2**63 - 1, strict=True)]],
        Field(min_length=1, max_length=cv.MAX_PLACE_IDS),
    ]


def _fail(exc: cv.ClusterRuleError) -> HTTPException:
    code = status.HTTP_409_CONFLICT
    if isinstance(exc, cv.RuleNotFound):
        code = status.HTTP_404_NOT_FOUND
    elif isinstance(exc, cv.RuleForbidden):
        code = status.HTTP_403_FORBIDDEN
    return HTTPException(code, str(exc))


@router.get("/clusters/controls")
async def get_controls(pools: PoolsDep) -> dict[str, Any]:
    """Return the presets, the saved rules and the limits of the cluster controls."""
    async with pools.app.connection() as conn:
        return scrub(await cv.controls(conn))


@router.post("/clusters/query")
async def query_clusters(body: cv.ParamsIn, pools: PoolsDep) -> Response:
    """Find the clusters for the given values. The query writes nothing."""
    async with pools.app.connection() as conn:
        try:
            async with conn.transaction():
                await conn.execute(f"SET LOCAL statement_timeout = {QUERY_TIMEOUT_MS}")  # type: ignore[arg-type]
                rows = await cv.cluster_rows(conn, body.to_params())
        except errors.QueryCanceled:
            raise HTTPException(
                status.HTTP_503_SERVICE_UNAVAILABLE, "The cluster query took too long. Try again."
            ) from None
    payload = scrub(cv.feature_collection(rows))
    return Response(
        content=json.dumps(payload, separators=(",", ":"), ensure_ascii=False),
        media_type=GEOJSON_MEDIA_TYPE,
        headers={"Cache-Control": "private, no-store"},
    )


@router.post("/clusters/places")
async def cluster_places(body: PlaceIds, pools: PoolsDep) -> dict[str, Any]:
    """Return the places of one cluster with each status and its reason."""
    async with pools.app.connection() as conn:
        return scrub({"places": await cv.place_list(conn, body.place_ids)})


@router.post("/clusters/rules", status_code=status.HTTP_201_CREATED)
async def create_rule(body: cv.RuleIn, session: SessionDep, pools: PoolsDep) -> dict[str, Any]:
    """Save the values as a rule."""
    async with pools.app.connection() as conn:
        try:
            rule = await cv.create_rule(
                conn, body, user_id=session.user_id, role=session.role, route="/api/clusters/rules"
            )
        except cv.ClusterRuleError as exc:
            raise _fail(exc) from None
    return scrub(rule)


@router.put("/clusters/rules/{rule_id}")
async def update_rule(
    rule_id: RuleId, body: cv.RuleIn, session: SessionDep, pools: PoolsDep
) -> dict[str, Any]:
    """Change a saved rule."""
    async with pools.app.connection() as conn:
        try:
            rule = await cv.update_rule(
                conn,
                rule_id,
                body,
                user_id=session.user_id,
                role=session.role,
                route=f"/api/clusters/rules/{rule_id}",
            )
        except cv.ClusterRuleError as exc:
            raise _fail(exc) from None
    return scrub(rule)


@router.delete("/clusters/rules/{rule_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_rule(rule_id: RuleId, session: SessionDep, pools: PoolsDep) -> Response:
    """Delete a saved rule and its stored clusters."""
    async with pools.app.connection() as conn:
        try:
            await cv.delete_rule(
                conn,
                rule_id,
                user_id=session.user_id,
                role=session.role,
                route=f"/api/clusters/rules/{rule_id}",
            )
        except cv.ClusterRuleError as exc:
            raise _fail(exc) from None
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.get("/clusters/listing-distances")
async def listing_distances(request: Request, pools: PoolsDep) -> Response:
    """Return the distance from each listing to the nearest stored cluster of each intent."""
    async with pools.app.connection() as conn:
        payload = await cv.listing_distances(conn)
    return etag_response(request, payload)


@router.get("/listings/{listing_id}/clusters")
async def listing_clusters(listing_id: ListingId, pools: PoolsDep) -> dict[str, Any]:
    """Return "inside" or the distance to the nearest stored cluster of each saved rule."""
    async with pools.app.connection() as conn:
        lines = await cv.listing_lines(conn, listing_id)
    if lines is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "The listing does not exist.")
    return scrub({"clusters": lines})
