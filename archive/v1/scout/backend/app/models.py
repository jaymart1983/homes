from __future__ import annotations

from pydantic import BaseModel, Field


class ListingNear(BaseModel):
    id: str
    address: str | None = None
    lat: float
    lng: float
    price: int | None = None
    beds: int | None = None
    baths: float | None = None
    sqft: int | None = None
    is_open_house: bool = False
    distance_m: float
    thumbnail_url: str | None = None
    url: str | None = None


class LatLng(BaseModel):
    lat: float
    lng: float


class RouteFilters(BaseModel):
    min_beds: int | None = None
    open_house_only: bool = False
    max_price: int | None = None


class MostHousesRequest(BaseModel):
    origin: LatLng
    destination: LatLng
    filters: RouteFilters = RouteFilters()
    # Use the relay cap by default so the master itinerary isn't truncated to ~9.
    max_stops: int | None = Field(default=None, description="None -> server default")
    corridor_m: float | None = None
    randomness: float = Field(default=0.0, ge=0.0, le=1.0)
    mode: str = Field(default="relay", pattern="^(relay|handoff)$")


class RouteStop(BaseModel):
    id: str
    seq: int
    lat: float
    lng: float
    score: float
    detour_m: float
    address: str | None = None
    price: int | None = None
    thumbnail_url: str | None = None
    url: str | None = None
    selected: bool = True


class Itinerary(BaseModel):
    itinerary_id: str | None = None
    origin: LatLng
    destination: LatLng
    stops: list[RouteStop]
    candidates: list[RouteStop] = []   # other listings near the route (not selected)
    direct_m: float
    total_added_m: float
    considered: int
    mode: str


class AdvanceEvent(BaseModel):
    """Emitted to the phone when the leg-relay should move to the next stop."""
    itinerary_id: str
    next_stop: RouteStop | None
    completed_ids: list[str]
    final_destination: LatLng
    message: str
