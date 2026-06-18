"""
One-shot: load US state boundaries into PostGIS and assign a `state` to every
campground via a spatial join (point-in-polygon). Fast, no per-row API calls, so
even remote/federal sites get at least a state. Re-runnable.

Usage (throwaway container on the compose net):
  docker run --rm --network scout_default -e SCOUT_PG_HOST=postgres \
    -e SCOUT_PG_PASSWORD=... -v /mnt/user/appdata/scout/db:/db python:3.12-slim \
    bash -lc "pip -q install asyncpg && python /db/states.py"
"""
from __future__ import annotations

import asyncio
import json
import os
import urllib.request

import asyncpg

GEOJSON_URL = "https://raw.githubusercontent.com/PublicaMundi/MappingAPI/master/data/geojson/us-states.json"
DSN = (
    f"postgresql://{os.getenv('SCOUT_PG_USER','scout')}:"
    f"{os.getenv('SCOUT_PG_PASSWORD','scout')}@"
    f"{os.getenv('SCOUT_PG_HOST','postgres')}:"
    f"{os.getenv('SCOUT_PG_PORT','5432')}/{os.getenv('SCOUT_PG_DB','scout')}"
)


async def main():
    with urllib.request.urlopen(GEOJSON_URL, timeout=30) as r:
        data = json.load(r)
    conn = await asyncpg.connect(DSN)
    await conn.execute(
        "CREATE TABLE IF NOT EXISTS us_states (name TEXT PRIMARY KEY, geom geometry(Geometry,4326));")
    await conn.execute("TRUNCATE us_states;")
    for f in data["features"]:
        await conn.execute(
            """INSERT INTO us_states (name, geom)
               VALUES ($1, ST_SetSRID(ST_GeomFromGeoJSON($2), 4326))
               ON CONFLICT (name) DO UPDATE SET geom = EXCLUDED.geom""",
            f["properties"]["name"], json.dumps(f["geometry"]))
    await conn.execute("CREATE INDEX IF NOT EXISTS us_states_gix ON us_states USING GIST (geom);")

    # Assign state to every campground missing one (point-in-polygon).
    res = await conn.execute(
        """UPDATE campgrounds c
           SET meta = jsonb_set(COALESCE(c.meta, '{}'::jsonb), '{state}', to_jsonb(s.name))
           FROM us_states s
           WHERE c.geom IS NOT NULL
             AND ST_Intersects(s.geom, c.geom::geometry)
             AND COALESCE(c.meta->>'state', '') = ''""")
    total = await conn.fetchval("SELECT count(*) FROM campgrounds")
    with_state = await conn.fetchval("SELECT count(*) FROM campgrounds WHERE meta->>'state' IS NOT NULL")
    print(f"states loaded: {len(data['features'])}; updated: {res}; "
          f"campgrounds with state: {with_state}/{total}")
    await conn.close()


if __name__ == "__main__":
    asyncio.run(main())
