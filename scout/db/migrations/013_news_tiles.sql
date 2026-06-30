-- News tiles + AI curation: image for the tiled view, plus AI category/relevance.
ALTER TABLE news_items ADD COLUMN IF NOT EXISTS image_url TEXT;
ALTER TABLE news_items ADD COLUMN IF NOT EXISTS category  TEXT;      -- policy|development|market|infrastructure|community
ALTER TABLE news_items ADD COLUMN IF NOT EXISTS relevance REAL;      -- 0..1 (AI); NULL for RSS items
ALTER TABLE news_items ADD COLUMN IF NOT EXISTS ai        BOOLEAN NOT NULL DEFAULT FALSE;
