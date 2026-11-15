-- migrate:up
-- Work package UI-01. Saved searches (proposal-data-first.md section 3.5, PLAN.md section 13.3 row UI-01).
-- A saved search holds the filters of one person and the notify choice: none, feed, push or mail.
-- scout/scout/core/saved_search.py validates the filters with one Pydantic model.
-- The phase 1 UI offers none, feed and push. The value mail waits for the mail packages.
SET LOCAL ROLE scout_owner;

CREATE TABLE core.saved_search (
  id           bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  user_id      int NOT NULL REFERENCES auth.app_user(id),
  name         text NOT NULL CHECK (length(btrim(name)) BETWEEN 1 AND 80),
  entity_type  text NOT NULL DEFAULT 'listing' CHECK (entity_type IN ('listing', 'place', 'event')),
  filters      jsonb NOT NULL CHECK (jsonb_typeof(filters) = 'object'),
  notify       text NOT NULL DEFAULT 'feed' CHECK (notify IN ('none', 'feed', 'push', 'mail')),
  created_via  text NOT NULL CHECK (created_via IN ('ui', 'mcp', 'parser', 'agent', 'migration')),
  created_at   timestamptz NOT NULL DEFAULT now(),
  updated_at   timestamptz NOT NULL DEFAULT now(),
  CONSTRAINT saved_search_name_per_user UNIQUE (user_id, entity_type, name)
);
CREATE INDEX saved_search_notify_ix ON core.saved_search (notify) WHERE notify <> 'none';
COMMENT ON TABLE core.saved_search IS 'Saved searches of each person ("our criteria"). The Feed, the push job and the AI agents read them.';
COMMENT ON COLUMN core.saved_search.id IS 'Saved search id.';
COMMENT ON COLUMN core.saved_search.user_id IS 'Person that owns the saved search.';
COMMENT ON COLUMN core.saved_search.name IS 'Name that the person gave the search. Unique for each person and entity type.';
COMMENT ON COLUMN core.saved_search.entity_type IS 'Record type of the search: listing, place or event. Phase 1 uses listing only.';
COMMENT ON COLUMN core.saved_search.filters IS 'Filter values as JSON. The Pydantic model ListingFilters in scout/scout/core/saved_search.py validates them.';
COMMENT ON COLUMN core.saved_search.notify IS 'Notify choice for new matches: none, feed, push or mail.';
COMMENT ON COLUMN core.saved_search.created_via IS 'Channel that created the search: ui, mcp, parser, agent or migration.';
COMMENT ON COLUMN core.saved_search.created_at IS 'Time when the row was created.';
COMMENT ON COLUMN core.saved_search.updated_at IS 'Time of the last change.';

GRANT SELECT, INSERT, UPDATE, DELETE ON core.saved_search TO scout_app;
GRANT SELECT ON core.saved_search TO scout_worker;
GRANT SELECT, INSERT, UPDATE ON core.saved_search TO scout_explorer;
GRANT SELECT ON core.saved_search TO scout_readonly;

RESET ROLE;

-- migrate:down
SET LOCAL ROLE scout_owner;
DROP TABLE core.saved_search;
RESET ROLE;
