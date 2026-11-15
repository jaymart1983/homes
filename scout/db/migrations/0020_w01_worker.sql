-- migrate:up
-- Work package W-01. Worker heartbeat and the install defaults of the egress switches
-- (PLAN.md section 13.3 row W-01, proposal-data-first.md sections 1.2, 1.5 and 6.2).
SET LOCAL ROLE scout_owner;

CREATE TABLE jobs.worker_heartbeat (
  id            bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  at            timestamptz NOT NULL DEFAULT now(),
  instance      text NOT NULL CHECK (instance ~ '^[a-z0-9-]{1,64}$'),
  hostname      text NOT NULL CHECK (length(hostname) <= 255),
  pid           int NOT NULL CHECK (pid > 0),
  started_at    timestamptz NOT NULL,
  version       text NOT NULL CHECK (length(version) <= 64),
  running_jobs  int NOT NULL DEFAULT 0 CHECK (running_jobs >= 0),
  global_pause  boolean NOT NULL
);
CREATE INDEX worker_heartbeat_at_ix ON jobs.worker_heartbeat (at DESC);
COMMENT ON TABLE jobs.worker_heartbeat IS 'One row each minute from each running worker process. The worker deletes rows older than 7 days.';
COMMENT ON COLUMN jobs.worker_heartbeat.id IS 'Row id.';
COMMENT ON COLUMN jobs.worker_heartbeat.at IS 'Time of the heartbeat.';
COMMENT ON COLUMN jobs.worker_heartbeat.instance IS 'Random id of the worker process. A restart gives a new id.';
COMMENT ON COLUMN jobs.worker_heartbeat.hostname IS 'Host name of the worker container.';
COMMENT ON COLUMN jobs.worker_heartbeat.pid IS 'Process id of the worker in the container.';
COMMENT ON COLUMN jobs.worker_heartbeat.started_at IS 'Start time of the worker process.';
COMMENT ON COLUMN jobs.worker_heartbeat.version IS 'Version of the scout package in the worker image.';
COMMENT ON COLUMN jobs.worker_heartbeat.running_jobs IS 'Count of jobs that the worker ran at the heartbeat.';
COMMENT ON COLUMN jobs.worker_heartbeat.global_pause IS 'Value of the global pause that the worker read at the heartbeat.';

GRANT SELECT, INSERT, DELETE ON jobs.worker_heartbeat TO scout_worker;
GRANT SELECT ON jobs.worker_heartbeat TO scout_app, scout_explorer;

-- Global pause (proposal-data-first.md section 6.2, control 9). One setting stops all providers.
-- The install default is "paused". A missing row also means "paused". The owner turns it off before the first live run.
INSERT INTO ops.setting (key, value, updated_by)
VALUES ('egress.global_pause', 'true'::jsonb, 'migration:w-01')
ON CONFLICT (key) DO NOTHING;

RESET ROLE;

-- migrate:down
SET LOCAL ROLE scout_owner;
DELETE FROM ops.setting WHERE key = 'egress.global_pause' AND updated_by = 'migration:w-01';
DROP TABLE jobs.worker_heartbeat;
RESET ROLE;
