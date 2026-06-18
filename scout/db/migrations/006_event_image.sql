-- Event thumbnail (from schema.org JSON-LD `image`) for tiles + modal.
ALTER TABLE events ADD COLUMN IF NOT EXISTS image TEXT;
