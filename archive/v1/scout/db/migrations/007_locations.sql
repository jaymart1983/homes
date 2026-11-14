-- Central location management. Each row = a place the user wants Scout to keep
-- fresh, plus which sources to pull there. The scheduler reconciles recurring
-- scrape_queue jobs from this table (jobs tagged params.location_id).
CREATE TABLE IF NOT EXISTS locations (
    id         BIGSERIAL PRIMARY KEY,
    label      TEXT NOT NULL,                 -- "Boise, ID"
    lat        DOUBLE PRECISION,
    lng        DOUBLE PRECISION,
    radius_mi  INT NOT NULL DEFAULT 25,
    sources    JSONB NOT NULL DEFAULT '[]'::jsonb,  -- ["listings","campgrounds","events"]
    enabled    BOOLEAN NOT NULL DEFAULT TRUE,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
