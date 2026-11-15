-- Work package P0-05. Reject report of the legacy import (PLAN.md section 12.2 step 9).
--
-- Run this file after import.sql. It changes no data. It prints Markdown text.
-- Usage:
--   psql -X -At -v ON_ERROR_STOP=1 -d scoutguide -f report.sql > legacy-import-report-<date>.md
--
-- The report holds counts, reasons and old IDs only. It holds no address, no e-mail address,
-- no password hash and no portal image URL. Old user rows show the new user name only.
\set ON_ERROR_STOP on
\pset footer off

SELECT '# Legacy import report';
SELECT '';
SELECT format('- Import run: jobs.run id %s, started %s, finished %s, outcome %s.',
              r.id, to_char(r.started_at AT TIME ZONE 'UTC', 'YYYY-MM-DD HH24:MI:SS "UTC"'),
              coalesce(to_char(r.finished_at AT TIME ZONE 'UTC', 'YYYY-MM-DD HH24:MI:SS "UTC"'), '-'),
              coalesce(r.outcome, '-'))
  FROM jobs.run r
 WHERE r.id = (SELECT max(id) FROM jobs.run WHERE kind = 'import' AND requested_by = 'migration:legacy');
SELECT format('- Database: %s. PostGIS: %s.', current_database(), public.postgis_lib_version());
SELECT '';

SELECT '## 1. Rows read, moved and archived';
SELECT '';
SELECT '| Old table | Read | Moved | Archived | Of the archived: rejects |';
SELECT '|---|---:|---:|---:|---:|';
SELECT format('| `%s` | %s | %s | %s | %s |', old_table, count(*),
              count(*) FILTER (WHERE action = 'moved'), count(*) FILTER (WHERE action = 'archived'),
              count(*) FILTER (WHERE reason LIKE 'reject:%'))
  FROM legacy.import_log GROUP BY old_table ORDER BY old_table;
SELECT format('| `listing_snapshots` | %s | %s change events | %s | 0 |', t.n, e.n, t.n - m.n)
  FROM (SELECT count(*) AS n FROM legacy.listing_snapshots) t,
       (SELECT count(*) AS n FROM legacy.listing_snapshots st
          JOIN legacy.import_log i ON i.old_table = 'listings' AND i.old_id = st.listing_id AND i.action = 'moved') m,
       (SELECT count(*) AS n FROM core.listing_event
         WHERE run_id = (SELECT max(id) FROM jobs.run WHERE kind = 'import' AND requested_by = 'migration:legacy')) e;
SELECT '';
SELECT 'Listing rule check: moved plus archived listings = ' ||
       (SELECT count(*) FROM legacy.import_log WHERE old_table = 'listings') ||
       '. Old listings = ' || (SELECT count(*) FROM legacy.listings) || '.';
SELECT 'Snapshots of moved listings that are not change rows, and all snapshots of archived listings, stay in legacy.listing_snapshots and in the archive dump.';
SELECT '';

SELECT '## 2. Reasons';
SELECT '';
SELECT '| Old table | Action | Reason | Rows |';
SELECT '|---|---|---|---:|';
SELECT format('| `%s` | %s | %s | %s |', old_table, action, reason, count(*))
  FROM legacy.import_log GROUP BY old_table, action, reason ORDER BY old_table, action DESC, count(*) DESC, reason;
SELECT '';

SELECT '## 3. Listing details';
SELECT '';
SELECT '| Item | Rows |';
SELECT '|---|---:|';
SELECT format('| Moved listings with a known price | %s |', count(*) FILTER (WHERE (detail ->> 'price_known')::boolean))
  FROM legacy.import_log WHERE old_table = 'listings' AND action = 'moved';
SELECT format('| Moved listings with no known price (price_known = false) | %s |', count(*) FILTER (WHERE NOT (detail ->> 'price_known')::boolean))
  FROM legacy.import_log WHERE old_table = 'listings' AND action = 'moved';
SELECT format('| Moved Redfin rows with core.listing_external_id | %s |', count(*))
  FROM core.listing_external_id x JOIN legacy.import_log i ON i.new_id = x.listing_id
 WHERE i.old_table = 'listings' AND i.action = 'moved' AND x.scheme = 'redfin';
SELECT format('| Moved Zillow rows (facts only, no photo, no external id) | %s |', count(*))
  FROM legacy.import_log WHERE old_table = 'listings' AND action = 'moved' AND old_id LIKE 'zillow:%';
SELECT format('| Thumbnails kept as core.listing_photo seq 0 | %s |', count(*) FILTER (WHERE detail ->> 'photo' = 'kept'))
  FROM legacy.import_log WHERE old_table = 'listings' AND action = 'moved';
SELECT format('| Thumbnails dropped (not a Redfin /photo/ URL) | %s |', count(*) FILTER (WHERE detail ->> 'photo' = 'dropped'))
  FROM legacy.import_log WHERE old_table = 'listings' AND action = 'moved';
SELECT format('| Moved listings with no thumbnail | %s |', count(*) FILTER (WHERE detail ->> 'photo' = 'none'))
  FROM legacy.import_log WHERE old_table = 'listings' AND action = 'moved';
SELECT '';

SELECT '## 4. Values that the import dropped (field rejects)';
SELECT '';
SELECT '| Old table | Field | Reason | Rows |';
SELECT '|---|---|---|---:|';
SELECT format('| `%s` | `%s` | %s | %s |', old_table, field, reason, count(*))
  FROM legacy.import_field_reject GROUP BY old_table, field, reason ORDER BY old_table, field, reason;
SELECT '| (none) | | | 0 |' WHERE NOT EXISTS (SELECT 1 FROM legacy.import_field_reject);
SELECT '';

SELECT '## 5. Rejected rows';
SELECT '';
SELECT 'A rejected row is an old row that the import could not use. It stays in the schema legacy and in the archive dump.';
SELECT '';
SELECT '| Old table | Old ID | Reason |';
SELECT '|---|---|---|';
SELECT format('| `%s` | `%s` | %s |', old_table, old_id, substr(reason, 8))
  FROM legacy.import_log WHERE reason LIKE 'reject:%' ORDER BY old_table, old_id;
SELECT '| (none) | | |' WHERE NOT EXISTS (SELECT 1 FROM legacy.import_log WHERE reason LIKE 'reject:%');
SELECT '';

SELECT '## 6. Users and settings';
SELECT '';
SELECT format('- User `%s`: role %s, password hash moved: %s, TOTP: enroll again.',
              old_id, detail ->> 'role', detail ->> 'password_hash_moved')
  FROM legacy.import_log WHERE old_table = 'users' ORDER BY detail ->> 'role', old_id;
SELECT format('- Old setting key `%s`: %s (%s).', old_id, action, reason)
  FROM legacy.import_log WHERE old_table = 'app_settings' ORDER BY old_id;
SELECT '- No old setting keys.' WHERE NOT EXISTS (SELECT 1 FROM legacy.import_log WHERE old_table = 'app_settings');
SELECT '';
SELECT 'End of report.';
