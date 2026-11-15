"""Property context API of the listing panel (work package PC-9, subsystem-property-context.md 6.6).

Route:
- GET /api/listings/{id}/property-context   the insurance estimate, the tax lines, the hazards, the parcel
                                            and the permit links of one listing.

Rules:
- The route needs a full session.
- The route reads stored rows only. It sends no outbound request and queues no job (design section 7,
  rule 1). The daily worker batch calculates the values.
- A link in the response is text for a person to tap. The server never fetches it.
- The MCP read tool get_property_context returns the same view (scout.records.property_context.load).
"""

from __future__ import annotations

from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException, Path, Request, status
from fastapi.encoders import jsonable_encoder

from scout.api.output_filter import scrub
from scout.auth.deps import check_change, get_pools, require_user
from scout.records import property_context as pcx

ListingId = Annotated[int, Path(ge=1, le=2**63 - 1)]

router = APIRouter(
    prefix="/api", tags=["property-context"], dependencies=[Depends(require_user), Depends(check_change)]
)


@router.get("/listings/{listing_id}/property-context")
async def get_property_context(listing_id: ListingId, request: Request) -> dict[str, Any]:
    """Return the stored property context of one listing. This route sends no outbound request."""
    async with get_pools(request).app.connection() as conn:
        view = await pcx.load(conn, listing_id)
    if view is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, f"The listing {listing_id} does not exist.")
    return scrub(jsonable_encoder(view))
