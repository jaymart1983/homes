"""Place card photos API (scout.core.place_photos). The app sends no outbound request.

Routes (each needs a full session, a POST also needs the CSRF token and the app origin):
- POST /api/places/{id}/photos              the card opened. Start a search when none is fresh.
- GET  /api/places/{id}/photos              the current state (the card polls while a load waits).
- POST /api/places/{id}/photos/{i}          an arrow moved to photo i. Load it once.
- GET  /api/places/{id}/photos/{i}/image?v= the image bytes, from the app origin (CSP E-7 stays as it is).

A place with no photo, the provider off, no key or a cap give state "none". No route gives an error for them.
The image answer has Cache-Control "private, max-age=600": the browser keeps it 10 minutes at most.
"""

from __future__ import annotations

from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException, Path, Query, Request, Response, status

from scout.api.output_filter import scrub
from scout.auth.deps import check_change, get_pools, require_user
from scout.core import place_photos as pp

PlaceId = Annotated[int, Path(ge=1, le=2**63 - 1)]
Index = Annotated[int, Path(ge=0, le=4)]
SetId = Annotated[int, Query(alias="v", ge=1, le=2**63 - 1)]

IMAGE_CACHE = "private, max-age=600"

router = APIRouter(
    prefix="/api/places", tags=["place-photos"], dependencies=[Depends(require_user), Depends(check_change)]
)


@router.post("/{place_id}/photos")
async def post_photos(place_id: PlaceId, request: Request) -> dict[str, Any]:
    async with get_pools(request).app.connection() as conn:
        try:
            view = await pp.request_photos(conn, place_id)
        except pp.PlaceMissing:
            raise HTTPException(status.HTTP_404_NOT_FOUND, "The place does not exist.") from None
    return scrub(view)


@router.get("/{place_id}/photos")
async def get_photos(place_id: PlaceId, request: Request) -> dict[str, Any]:
    async with get_pools(request).app.connection() as conn:
        view = await pp.read_view(conn, place_id)
    return scrub(view)


@router.post("/{place_id}/photos/{index}")
async def post_photo(place_id: PlaceId, index: Index, request: Request) -> dict[str, Any]:
    async with get_pools(request).app.connection() as conn:
        view = await pp.request_image(conn, place_id, index)
    return scrub(view)


@router.get("/{place_id}/photos/{index}/image")
async def get_image(place_id: PlaceId, index: Index, set_id: SetId, request: Request) -> Response:
    async with get_pools(request).app.connection() as conn:
        found = await pp.read_image(conn, place_id, index, set_id)
    if found is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "The photo is not ready or has expired.")
    kind, data = found
    return Response(content=data, media_type=kind, headers={"Cache-Control": IMAGE_CACHE})
