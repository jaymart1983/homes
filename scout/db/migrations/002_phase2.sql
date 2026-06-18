-- Phase 2 migration: campground watches, listing source area cache, itinerary
-- persistence. Idempotent (IF NOT EXISTS) so it is safe to re-apply.

-- What to monitor on recreation.gov / Idaho: a campground + a date range.
CREATE TABLE IF NOT EXISTS campground_watches (
    id            BIGSERIAL PRIMARY KEY,
    campground_id TEXT NOT NULL,
    label         TEXT,
    start_date    DATE NOT NULL,
    end_date      DATE NOT NULL,
    enabled       BOOLEAN NOT NULL DEFAULT TRUE,
    created_at    TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE (campground_id, start_date, end_date)
);

-- Persist the route itineraries + relay progress (was in-memory in the prototype)
-- so the leg-relay survives backend restarts and works across worker processes.
CREATE TABLE IF NOT EXISTS itineraries (
    id            TEXT PRIMARY KEY,
    payload       JSONB NOT NULL,                 -- full Itinerary response model
    completed_ids TEXT[] NOT NULL DEFAULT '{}',   -- relay progress
    created_at    TIMESTAMPTZ NOT NULL DEFAULT now()
);

-- Remember which geographic areas listings were pulled for + when (rate-limit
-- friendliness for the RapidAPI source).
CREATE TABLE IF NOT EXISTS listing_area_pulls (
    id          BIGSERIAL PRIMARY KEY,
    source_site TEXT NOT NULL,
    bbox        geography(Polygon, 4326),
    label       TEXT,
    listings    INTEGER DEFAULT 0,
    pulled_at   TIMESTAMPTZ NOT NULL DEFAULT now()
);

-- Listings need a source_site default-friendly upsert; ensure helpful indexes.
CREATE INDEX IF NOT EXISTS avail_changes_recent_ix
    ON availability_changes (detected_at DESC);
CREATE INDEX IF NOT EXISTS listings_open_house_ix
    ON listings (is_open_house) WHERE is_open_house = TRUE;
