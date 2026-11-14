-- Dynamic collections: a registry of runtime-defined data types + a generic JSONB
-- records table (no per-type DDL). Records carry an optional geography point.
CREATE TABLE IF NOT EXISTS collections (
    name        TEXT PRIMARY KEY,
    label       TEXT NOT NULL,
    fields      JSONB NOT NULL DEFAULT '[]'::jsonb,
    has_geom    BOOLEAN NOT NULL DEFAULT FALSE,
    created_at  TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at  TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS collection_records (
    collection  TEXT NOT NULL REFERENCES collections(name) ON DELETE CASCADE,
    id          BIGSERIAL,
    data        JSONB NOT NULL DEFAULT '{}'::jsonb,
    geom        geography(Point, 4326),
    created_at  TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at  TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (collection, id)
);
CREATE INDEX IF NOT EXISTS coll_rec_coll_ix ON collection_records (collection, updated_at DESC);
CREATE INDEX IF NOT EXISTS coll_rec_data_gin ON collection_records USING GIN (data jsonb_path_ops);
CREATE INDEX IF NOT EXISTS coll_rec_geom_gix ON collection_records USING GIST (geom);
