-- ───────────────────────── Research + News ─────────────────────────
-- Research items: a feasibility/research entry the user tracks, optionally linked
-- to a listing and/or a saved location. A recurring `research_watch` job diffs the
-- linked listing (price/status/delisted), looks for new nearby listings, and matches
-- fresh news_items — emitting research_events + notifications on change.
CREATE TABLE IF NOT EXISTS research_items (
    id          BIGSERIAL PRIMARY KEY,
    title       TEXT NOT NULL,
    area        TEXT,                                  -- "Donnelly, ID (near Tamarack)"
    address     TEXT,                                  -- specific address, if any
    listing_id  TEXT REFERENCES listings(id) ON DELETE SET NULL,
    location_id BIGINT REFERENCES locations(id) ON DELETE SET NULL,
    notes       TEXT,                                  -- the feasibility report (markdown ok)
    keywords    TEXT[] NOT NULL DEFAULT '{}',          -- extra news-match terms ("Tamarack")
    notify      JSONB NOT NULL DEFAULT
                '{"price":true,"status":true,"new_in_area":true,"delisted":true,"news":true}'::jsonb,
    last_price  INTEGER,                               -- snapshot of linked listing for diffing
    last_status TEXT,
    lat         DOUBLE PRECISION,                      -- center for new-in-area scan
    lng         DOUBLE PRECISION,
    radius_mi   INT NOT NULL DEFAULT 10,
    enabled     BOOLEAN NOT NULL DEFAULT TRUE,
    created_at  TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at  TIMESTAMPTZ NOT NULL DEFAULT now(),     -- bumped each watch pass (= "since last check")
    checked_at  TIMESTAMPTZ                             -- last successful watch pass
);

-- Append-only change log per research item (what the watch detected).
CREATE TABLE IF NOT EXISTS research_events (
    id          BIGSERIAL PRIMARY KEY,
    item_id     BIGINT NOT NULL REFERENCES research_items(id) ON DELETE CASCADE,
    kind        TEXT NOT NULL,                          -- price | status | new_listing | delisted | news
    summary     TEXT NOT NULL,
    data        JSONB NOT NULL DEFAULT '{}'::jsonb,
    seen        BOOLEAN NOT NULL DEFAULT FALSE,
    created_at  TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS research_events_ix ON research_events (item_id, created_at DESC);

-- News items scraped from Google News RSS, one query per enabled location.
CREATE TABLE IF NOT EXISTS news_items (
    id          BIGSERIAL PRIMARY KEY,
    url         TEXT NOT NULL,
    url_key     TEXT NOT NULL UNIQUE,                   -- deduped link (truncated url)
    title       TEXT NOT NULL,
    source      TEXT,
    summary     TEXT,
    area        TEXT,                                   -- producing location label
    location_id BIGINT REFERENCES locations(id) ON DELETE SET NULL,
    published   TIMESTAMPTZ,
    created_at  TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS news_items_recent_ix ON news_items (created_at DESC);
CREATE INDEX IF NOT EXISTS news_items_area_ix ON news_items (location_id, created_at DESC);
