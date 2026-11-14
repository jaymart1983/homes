-- Server-side scrape scheduler queue. A backend worker drains this gently, all
-- night, with no Claude involvement. Jobs can recur (refresh) until they expire.
CREATE TABLE IF NOT EXISTS scrape_queue (
    id            BIGSERIAL PRIMARY KEY,
    kind          TEXT NOT NULL,        -- realestate | campgrounds_osm | campgrounds_rec | events | photo_enrich
    location      TEXT,                 -- "Meridian, ID" / bbox / null
    params        JSONB NOT NULL DEFAULT '{}'::jsonb,
    priority      INT NOT NULL DEFAULT 100,   -- lower = sooner
    status        TEXT NOT NULL DEFAULT 'queued',  -- queued|running|done|error|blocked
    not_before    TIMESTAMPTZ NOT NULL DEFAULT now(),  -- pacing / backoff
    attempts      INT NOT NULL DEFAULT 0,
    last_error    TEXT,
    result        JSONB,
    recur_seconds INT,                  -- re-queue interval (refresh); null = one-shot
    expires_at    TIMESTAMPTZ,          -- stop recurring after this (events time range)
    created_at    TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at    TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS scrape_queue_pick_ix
    ON scrape_queue (status, not_before, priority);

-- Track which areas/events we monitor + their refresh window.
CREATE TABLE IF NOT EXISTS event_watches (
    id          BIGSERIAL PRIMARY KEY,
    location    TEXT NOT NULL,
    enabled     BOOLEAN NOT NULL DEFAULT TRUE,
    refresh_seconds INT NOT NULL DEFAULT 86400,
    expires_at  TIMESTAMPTZ,            -- null = indefinite
    created_at  TIMESTAMPTZ NOT NULL DEFAULT now()
);

-- events table: add venue + dedupe key + geocode-from-address support.
ALTER TABLE events ADD COLUMN IF NOT EXISTS venue TEXT;
ALTER TABLE events ADD COLUMN IF NOT EXISTS url TEXT;
ALTER TABLE events ADD COLUMN IF NOT EXISTS area TEXT;
CREATE INDEX IF NOT EXISTS events_area_ix ON events (area);

-- listings: mark photo-enrichment state so the priority queue knows what's pending.
ALTER TABLE listings ADD COLUMN IF NOT EXISTS photo_state TEXT NOT NULL DEFAULT 'pending';
-- pending = no photo yet; done = have one; skip = tried+failed
CREATE INDEX IF NOT EXISTS listings_photo_pending_ix
    ON listings (photo_state) WHERE photo_state = 'pending';
