"""
Seed sample data for local testing.

Usage:
    SCOUT_PG_HOST=localhost SCOUT_PG_PORT=5433 python db/seed.py

Generates listings scattered along and around the Nampa -> Boise, ID corridor
so /listings/near and /route/most-houses return meaningful results.
"""
from __future__ import annotations

import asyncio
import json
import os
import random

import asyncpg

DSN = (
    f"postgresql://{os.getenv('SCOUT_PG_USER','scout')}:"
    f"{os.getenv('SCOUT_PG_PASSWORD','scout')}@"
    f"{os.getenv('SCOUT_PG_HOST','localhost')}:"
    f"{os.getenv('SCOUT_PG_PORT','5433')}/"
    f"{os.getenv('SCOUT_PG_DB','scout')}"
)

# Direct line endpoints
NAMPA = (43.5407, -116.5635)
BOISE = (43.6150, -116.2023)

STREETS = ["Maple", "Oak", "Pine", "Cedar", "Birch", "Elm", "Aspen", "Willow",
           "Cherry", "Juniper", "Spruce", "Sycamore"]


def _lerp(a, b, t):
    return a + (b - a) * t


async def main():
    rng = random.Random(7)
    conn = await asyncpg.connect(DSN)
    await conn.execute("TRUNCATE listings CASCADE;")

    rows = []
    n = 60
    for i in range(n):
        t = rng.random()
        # base point along the corridor, plus perpendicular jitter
        base_lat = _lerp(NAMPA[0], BOISE[0], t)
        base_lng = _lerp(NAMPA[1], BOISE[1], t)
        # offset up to ~0.03 deg (~3km) off the line, weighted toward near-line
        off = (rng.random() ** 2) * 0.03 * rng.choice([-1, 1])
        lat = base_lat + off
        lng = base_lng + off * 0.6
        beds = rng.choice([2, 3, 3, 3, 4, 4, 5])
        baths = rng.choice([1.5, 2.0, 2.5, 3.0])
        price = rng.randint(280, 850) * 1000
        sqft = rng.randint(1100, 3800)
        is_oh = rng.random() < 0.35
        addr = f"{rng.randint(100,9999)} {rng.choice(STREETS)} {rng.choice(['St','Ave','Ln','Dr'])}, ID"
        lid = f"zillow:{1000+i}"
        # Placeholder front-of-house thumbnail + public link so the UI/app show the
        # photo + click-through before a real RapidAPI key is configured.
        thumb = f"https://picsum.photos/seed/{1000+i}/320/200"
        url = f"https://www.zillow.com/homedetails/{1000+i}_zpid/"
        rows.append((
            lid, "zillow", addr, lng, lat, price, beds, baths,
            sqft, "active", is_oh, thumb, json.dumps({"listing_url": url}),
        ))

    await conn.executemany(
        """
        INSERT INTO listings
          (id, source_site, address, geom, price, beds, baths, sqft, status,
           is_open_house, thumbnail_url, details)
        VALUES
          ($1,$2,$3, ST_MakePoint($4,$5)::geography, $6,$7,$8,$9,$10,$11,$12,$13::jsonb)
        """,
        rows,
    )

    # one campground for completeness
    await conn.execute(
        """INSERT INTO campgrounds (id, provider, name, geom)
           VALUES ('idaho:lucky-peak','idaho','Lucky Peak State Park',
                   ST_MakePoint(-116.05, 43.59)::geography)
           ON CONFLICT (id) DO NOTHING;"""
    )

    total = await conn.fetchval("SELECT count(*) FROM listings;")
    oh = await conn.fetchval("SELECT count(*) FROM listings WHERE is_open_house;")
    print(f"seeded {total} listings ({oh} open houses)")
    await conn.close()


if __name__ == "__main__":
    asyncio.run(main())
