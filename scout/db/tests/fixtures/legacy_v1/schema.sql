-- Test fixture of work package P0-05: a schema copy of the old Scout tables (v1).
-- Source: archive/v1/scout/db/schema.sql and migrations 003 to 014, and code/db-schema.md
-- section 4.3 for users and secrets (the live definitions exist only in the live database).
-- The fixture also has tables that must not move (secrets, api_tokens, itineraries, an n8n table).
-- Load it as the superuser into the old database "scout", which has PostGIS.

CREATE TABLE listings (
    id            TEXT PRIMARY KEY,
    source_site   TEXT NOT NULL,
    address       TEXT,
    geom          geography(Point, 4326),
    price         INTEGER,
    beds          INTEGER,
    baths         REAL,
    sqft          INTEGER,
    status        TEXT,
    is_open_house BOOLEAN NOT NULL DEFAULT FALSE,
    open_house_at TIMESTAMPTZ,
    thumbnail_url TEXT,
    details       JSONB NOT NULL DEFAULT '{}'::jsonb,
    first_seen    TIMESTAMPTZ NOT NULL DEFAULT now(),
    last_seen     TIMESTAMPTZ NOT NULL DEFAULT now(),
    photo_state   TEXT NOT NULL DEFAULT 'pending'
);
CREATE INDEX listings_geom_gix ON listings USING GIST (geom);
CREATE INDEX listings_filters_ix ON listings (beds, price, is_open_house);
CREATE INDEX listings_photo_pending_ix ON listings (photo_state) WHERE photo_state = 'pending';

CREATE TABLE listing_snapshots (
    id           BIGSERIAL PRIMARY KEY,
    listing_id   TEXT NOT NULL REFERENCES listings(id) ON DELETE CASCADE,
    price        INTEGER,
    status       TEXT,
    raw          JSONB,
    html_path    TEXT,
    observed_at  TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX listing_snap_ix ON listing_snapshots (listing_id, observed_at);

CREATE TABLE campgrounds (
    id          TEXT PRIMARY KEY,
    provider    TEXT NOT NULL,
    name        TEXT,
    geom        geography(Point, 4326),
    meta        JSONB NOT NULL DEFAULT '{}'::jsonb
);
CREATE INDEX campgrounds_geom_gix ON campgrounds USING GIST (geom);

CREATE TABLE events (
    id          TEXT PRIMARY KEY,
    source      TEXT NOT NULL,
    title       TEXT,
    category    TEXT,
    geom        geography(Point, 4326),
    starts_at   TIMESTAMPTZ,
    ends_at     TIMESTAMPTZ,
    size_estimate INTEGER,
    meta        JSONB NOT NULL DEFAULT '{}'::jsonb,
    venue       TEXT,
    url         TEXT,
    area        TEXT,
    image       TEXT
);
CREATE INDEX events_geom_gix ON events USING GIST (geom);

CREATE TABLE app_settings (
    key   TEXT PRIMARY KEY,
    value JSONB NOT NULL,
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE locations (
    id         BIGSERIAL PRIMARY KEY,
    label      TEXT NOT NULL,
    lat        DOUBLE PRECISION,
    lng        DOUBLE PRECISION,
    radius_mi  INT NOT NULL DEFAULT 25,
    sources    JSONB NOT NULL DEFAULT '[]'::jsonb,
    enabled    BOOLEAN NOT NULL DEFAULT TRUE,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE news_items (
    id          BIGSERIAL PRIMARY KEY,
    url         TEXT NOT NULL,
    url_key     TEXT NOT NULL UNIQUE,
    title       TEXT NOT NULL,
    source      TEXT,
    summary     TEXT,
    area        TEXT,
    location_id BIGINT REFERENCES locations(id) ON DELETE SET NULL,
    published   TIMESTAMPTZ,
    created_at  TIMESTAMPTZ NOT NULL DEFAULT now(),
    image_url   TEXT,
    category    TEXT,
    relevance   REAL,
    ai          BOOLEAN NOT NULL DEFAULT FALSE
);

CREATE TABLE roles (
    name        TEXT PRIMARY KEY,
    label       TEXT NOT NULL,
    description TEXT NOT NULL DEFAULT '',
    permissions TEXT[] NOT NULL DEFAULT '{}',
    builtin     BOOLEAN NOT NULL DEFAULT FALSE,
    created_at  TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at  TIMESTAMPTZ NOT NULL DEFAULT now()
);
INSERT INTO roles (name, label, permissions, builtin) VALUES
  ('admin', 'Admin', ARRAY['*'], TRUE), ('member', 'Member', ARRAY['map:view'], TRUE);

CREATE TABLE users (
    id           SERIAL PRIMARY KEY,
    email        TEXT NOT NULL UNIQUE,
    pw_hash      TEXT NOT NULL,
    is_admin     BOOLEAN NOT NULL DEFAULT FALSE,
    totp_secret  TEXT,
    totp_enabled BOOLEAN NOT NULL DEFAULT FALSE,
    created_at   TIMESTAMPTZ NOT NULL DEFAULT now(),
    role         TEXT NOT NULL DEFAULT 'member' REFERENCES roles(name) ON UPDATE CASCADE
);

-- Tables that must not move.
CREATE TABLE secrets (name TEXT PRIMARY KEY, value TEXT NOT NULL, updated_at TIMESTAMPTZ NOT NULL DEFAULT now());
CREATE TABLE api_tokens (id BIGSERIAL PRIMARY KEY, token_hash TEXT NOT NULL UNIQUE, name TEXT);
CREATE TABLE itineraries (id TEXT PRIMARY KEY, payload JSONB NOT NULL DEFAULT '{}'::jsonb);
CREATE TABLE workflow_entity (id TEXT PRIMARY KEY, name TEXT);
