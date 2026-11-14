"""
Postgres-backed itinerary + relay state (replaces the prototype's in-memory dicts
so the leg-relay survives backend restarts and works across worker processes).

The full Itinerary response model is stored as JSONB; relay progress is a text[]
of completed stop ids.
"""
from __future__ import annotations

import json

from .models import Itinerary


async def save(conn, it: Itinerary) -> None:
    await conn.execute(
        """INSERT INTO itineraries (id, payload, completed_ids)
           VALUES ($1, $2::jsonb, '{}')
           ON CONFLICT (id) DO UPDATE SET payload = EXCLUDED.payload""",
        it.itinerary_id, json.dumps(it.model_dump()),
    )


async def get(conn, itinerary_id: str) -> Itinerary | None:
    row = await conn.fetchrow("SELECT payload FROM itineraries WHERE id=$1", itinerary_id)
    if row is None:
        return None
    payload = row["payload"]
    if isinstance(payload, str):
        payload = json.loads(payload)
    return Itinerary(**payload)


async def exists(conn, itinerary_id: str) -> bool:
    return bool(await conn.fetchval("SELECT 1 FROM itineraries WHERE id=$1", itinerary_id))


async def completed(conn, itinerary_id: str) -> set[str]:
    row = await conn.fetchrow("SELECT completed_ids FROM itineraries WHERE id=$1", itinerary_id)
    return set(row["completed_ids"]) if row else set()


async def mark_arrived(conn, itinerary_id: str, stop_id: str) -> set[str]:
    """Add a stop to completed set (idempotent); return the updated set."""
    row = await conn.fetchrow(
        """UPDATE itineraries
           SET completed_ids = (
               SELECT array_agg(DISTINCT e)
               FROM unnest(completed_ids || ARRAY[$2]) AS e)
           WHERE id=$1
           RETURNING completed_ids""",
        itinerary_id, stop_id,
    )
    return set(row["completed_ids"]) if row else set()
