-- Work package P0-05. Old app_settings to ops.setting (PLAN.md section 12.3).
-- import.sql includes this file. Do not run it alone.
--
-- Rule: move only the keys that the new app uses. The phase 0 app reads no old key
-- (theme is a setting on each device, the home location is dropped, PLAN.md section 12.4).
-- Thus the map below is empty, and each old key is archived. A later package can add a pair
-- (old key, new key) to the map. The value must not hold a secret.

CREATE TEMP TABLE setting_map (old_key text PRIMARY KEY, new_key text NOT NULL) ON COMMIT DROP;
-- Example of a pair: INSERT INTO setting_map VALUES ('map_defaults', 'ui.map_defaults');

INSERT INTO ops.setting (key, value, updated_at, updated_by)
SELECT m.new_key, pg_temp.scrub(s.value), now(), 'migration:legacy'
  FROM legacy.app_settings s JOIN setting_map m ON m.old_key = s.key;

INSERT INTO legacy.import_log (old_table, old_id, action, reason, new_table, new_id, detail)
SELECT 'app_settings', s.key,
       CASE WHEN m.old_key IS NULL THEN 'archived' ELSE 'moved' END,
       CASE WHEN m.old_key IS NULL THEN 'not_used_by_new_app' ELSE 'used_by_new_app' END,
       CASE WHEN m.old_key IS NULL THEN NULL ELSE 'ops.setting' END,
       CASE WHEN m.old_key IS NULL THEN NULL ELSE 0 END,
       CASE WHEN m.old_key IS NULL THEN NULL ELSE jsonb_build_object('new_key', m.new_key) END
  FROM legacy.app_settings s LEFT JOIN setting_map m ON m.old_key = s.key;
