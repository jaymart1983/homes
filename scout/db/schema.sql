-- Scout schema (PostgreSQL + PostGIS)
-- Design notes:
--  * Geospatial columns are geography(Point,4326): ST_Distance returns meters and
--    the <-> KNN operator gives index-assisted nearest-first ordering.
--  * History is append-only (snapshots), never overwritten, so next-season trend
--    analysis is a straightforward query.
--  * Images live on the filesystem (the 4TB mount); only paths/urls live here.

CREATE EXTENSION IF NOT EXISTS postgis;

-- ───────────────────────── Real estate ─────────────────────────
CREATE TABLE IF NOT EXISTS listings (
    id            TEXT PRIMARY KEY,                 -- source-prefixed external id
    source_site   TEXT NOT NULL,                    -- zillow | trulia | homes | ...
    address       TEXT,
    geom          geography(Point, 4326),           -- geocoded lat/lng
    price         INTEGER,
    beds          INTEGER,
    baths         REAL,
    sqft          INTEGER,
    status        TEXT,                             -- active | pending | sold | ...
    is_open_house BOOLEAN NOT NULL DEFAULT FALSE,
    open_house_at TIMESTAMPTZ,
    thumbnail_url TEXT,
    details       JSONB NOT NULL DEFAULT '{}'::jsonb,
    first_seen    TIMESTAMPTZ NOT NULL DEFAULT now(),
    last_seen     TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS listings_geom_gix ON listings USING GIST (geom);
CREATE INDEX IF NOT EXISTS listings_filters_ix ON listings (beds, price, is_open_house);

-- Append-only history (price/status changes, raw payloads, html snapshots on disk).
CREATE TABLE IF NOT EXISTS listing_snapshots (
    id           BIGSERIAL PRIMARY KEY,
    listing_id   TEXT NOT NULL REFERENCES listings(id) ON DELETE CASCADE,
    price        INTEGER,
    status       TEXT,
    raw          JSONB,
    html_path    TEXT,
    observed_at  TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS listing_snap_ix ON listing_snapshots (listing_id, observed_at);

-- ───────────────────────── Campgrounds ─────────────────────────
CREATE TABLE IF NOT EXISTS campgrounds (
    id          TEXT PRIMARY KEY,
    provider    TEXT NOT NULL,                       -- recreation_gov | idaho | ...
    name        TEXT,
    geom        geography(Point, 4326),
    meta        JSONB NOT NULL DEFAULT '{}'::jsonb
);
CREATE INDEX IF NOT EXISTS campgrounds_geom_gix ON campgrounds USING GIST (geom);

CREATE TABLE IF NOT EXISTS sites (
    id            TEXT PRIMARY KEY,
    campground_id TEXT NOT NULL REFERENCES campgrounds(id) ON DELETE CASCADE,
    name          TEXT,
    attributes    JSONB NOT NULL DEFAULT '{}'::jsonb
);

-- Append-only availability snapshots: one row per (site, night) per scrape.
CREATE TABLE IF NOT EXISTS availability_snapshots (
    id           BIGSERIAL PRIMARY KEY,
    provider     TEXT NOT NULL,
    campground_id TEXT NOT NULL,
    site_id      TEXT NOT NULL,
    night        DATE NOT NULL,
    status       TEXT NOT NULL,                      -- available | reserved | closed
    price        INTEGER,
    observed_at  TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS avail_lookup_ix
    ON availability_snapshots (campground_id, night, observed_at);

-- Derived: unavailable -> available transitions (drives notifications).
CREATE TABLE IF NOT EXISTS availability_changes (
    id           BIGSERIAL PRIMARY KEY,
    campground_id TEXT NOT NULL,
    site_id      TEXT NOT NULL,
    night        DATE NOT NULL,
    from_status  TEXT,
    to_status    TEXT,
    detected_at  TIMESTAMPTZ NOT NULL DEFAULT now()
);

-- ───────────────────────── Events (later phase) ─────────────────────────
CREATE TABLE IF NOT EXISTS events (
    id          TEXT PRIMARY KEY,
    source      TEXT NOT NULL,                       -- ticketmaster | seatgeek | ...
    title       TEXT,
    category    TEXT,
    geom        geography(Point, 4326),
    starts_at   TIMESTAMPTZ,
    ends_at     TIMESTAMPTZ,
    size_estimate INTEGER,
    meta        JSONB NOT NULL DEFAULT '{}'::jsonb
);
CREATE INDEX IF NOT EXISTS events_geom_gix ON events USING GIST (geom);
CREATE INDEX IF NOT EXISTS events_time_ix ON events (starts_at);

-- ───────────────────────── Job tracking ─────────────────────────
CREATE TABLE IF NOT EXISTS scrape_jobs (
    id          TEXT PRIMARY KEY,
    kind        TEXT NOT NULL,                       -- realestate | campground | events
    target      TEXT,
    schedule    TEXT,                                -- cron-ish + jitter config (JSON in meta)
    meta        JSONB NOT NULL DEFAULT '{}'::jsonb,
    enabled     BOOLEAN NOT NULL DEFAULT TRUE
);

CREATE TABLE IF NOT EXISTS job_runs (
    id          BIGSERIAL PRIMARY KEY,
    job_id      TEXT NOT NULL REFERENCES scrape_jobs(id) ON DELETE CASCADE,
    started_at  TIMESTAMPTZ NOT NULL DEFAULT now(),
    finished_at TIMESTAMPTZ,
    status      TEXT NOT NULL DEFAULT 'running',     -- running | ok | error | captcha
    rows_written INTEGER DEFAULT 0,
    error       TEXT
);
CREATE INDEX IF NOT EXISTS job_runs_ix ON job_runs (job_id, started_at);

-- ───────────────────────── Phase 2 additions ─────────────────────────
-- (also shipped as db/migrations/002_phase2.sql for already-initialised DBs)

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

CREATE TABLE IF NOT EXISTS itineraries (
    id            TEXT PRIMARY KEY,
    payload       JSONB NOT NULL,
    completed_ids TEXT[] NOT NULL DEFAULT '{}',
    created_at    TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS listing_area_pulls (
    id          BIGSERIAL PRIMARY KEY,
    source_site TEXT NOT NULL,
    bbox        geography(Polygon, 4326),
    label       TEXT,
    listings    INTEGER DEFAULT 0,
    pulled_at   TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS avail_changes_recent_ix
    ON availability_changes (detected_at DESC);
CREATE INDEX IF NOT EXISTS listings_open_house_ix
    ON listings (is_open_house) WHERE is_open_house = TRUE;
