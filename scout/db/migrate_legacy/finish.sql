-- Work package P0-05. Close the job run of the legacy import.
-- import.sql includes this file. Do not run it alone.

UPDATE jobs.run r SET
  finished_at     = clock_timestamp(),
  outcome         = 'ok',
  complete_pull   = true,
  records_seen    = (SELECT count(*) FROM legacy.import_log),
  rows_created    = (SELECT count(*) FROM legacy.import_log WHERE action = 'moved'),
  rejects         = (SELECT count(*) FROM legacy.import_log WHERE reason LIKE 'reject:%')
                  + (SELECT count(*) FROM legacy.import_field_reject)
 WHERE r.id = pg_temp.run_id();
