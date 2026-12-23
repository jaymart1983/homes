-- migrate:up
-- Preferences of each person that go with the person to each device (owner, 2026-11-18).
-- The first preference: the Saved Area of the map ("map.saved_area": an area id, or null for All).
-- scout/scout/api/prefs.py reads and writes it. Each key has a short JSON value.
SET LOCAL ROLE scout_owner;

CREATE TABLE core.user_pref (
  user_id     int NOT NULL REFERENCES auth.app_user(id) ON DELETE CASCADE,
  key         text NOT NULL CHECK (key ~ '^[a-z][a-z0-9_.]{0,63}$'),
  value       jsonb NOT NULL CHECK (octet_length(value::text) <= 4000),
  updated_at  timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY (user_id, key)
);
COMMENT ON TABLE core.user_pref IS 'Preferences of each person that follow the person to each device, for example the map Saved Area.';
COMMENT ON COLUMN core.user_pref.user_id IS 'Person of the preference.';
COMMENT ON COLUMN core.user_pref.key IS 'Name of the preference, for example map.saved_area.';
COMMENT ON COLUMN core.user_pref.value IS 'JSON value of the preference, 4,000 bytes or fewer.';
COMMENT ON COLUMN core.user_pref.updated_at IS 'Time of the last change.';

-- The app reads and writes the preferences. The worker and the explorer read them.
GRANT SELECT, INSERT, UPDATE, DELETE ON core.user_pref TO scout_app;
GRANT SELECT ON core.user_pref TO scout_worker;
GRANT SELECT ON core.user_pref TO scout_explorer;

RESET ROLE;

-- migrate:down
SET LOCAL ROLE scout_owner;
DROP TABLE core.user_pref;
RESET ROLE;
