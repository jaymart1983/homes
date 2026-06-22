-- Declarative scraper registry. Each row is a spec the generic stealth-fetch+extract
-- engine runs into a target collection (n8n flows can also call /fetch_extract directly).
CREATE TABLE IF NOT EXISTS scrapers (
    name              TEXT PRIMARY KEY,
    label             TEXT NOT NULL,
    url               TEXT NOT NULL,
    row_selector      TEXT,
    fields            JSONB NOT NULL DEFAULT '[]'::jsonb,   -- [{key, selector, kind?, attr?}]
    wait_ms           INT NOT NULL DEFAULT 0,
    target_collection TEXT,
    schedule_seconds  INT,                                  -- null = manual only
    enabled           BOOLEAN NOT NULL DEFAULT TRUE,
    last_run          TIMESTAMPTZ,
    last_status       TEXT,
    last_count        INT,
    created_at        TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at        TIMESTAMPTZ NOT NULL DEFAULT now()
);
