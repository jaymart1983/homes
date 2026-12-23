-- migrate:up
-- Work package P0-03. Operations tables (proposal-data-first.md section 3.5, PLAN.md section 4.2).
SET LOCAL ROLE scout_owner;

CREATE TABLE ops.notification (
  id          bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  user_id     int REFERENCES auth.app_user(id) ON DELETE CASCADE,
  kind        text NOT NULL CHECK (kind ~ '^[a-z][a-z0-9_.]{0,63}$'),
  severity    text NOT NULL DEFAULT 'info' CHECK (severity IN ('info', 'warning', 'alert')),
  title       text NOT NULL CHECK (length(title) <= 200),
  body        text CHECK (length(body) <= 4000),
  link        text CHECK (link ~ '^/'),
  refs        jsonb NOT NULL DEFAULT '{}',
  created_at  timestamptz NOT NULL DEFAULT now(),
  read_at     timestamptz
);
CREATE INDEX notification_user_ix ON ops.notification (user_id, created_at DESC);
COMMENT ON TABLE ops.notification IS 'In-app inbox of each user.';
COMMENT ON COLUMN ops.notification.id IS 'Notification id.';
COMMENT ON COLUMN ops.notification.user_id IS 'Receiving user. Null means each admin user.';
COMMENT ON COLUMN ops.notification.kind IS 'Kind key, for example provider.blocked.';
COMMENT ON COLUMN ops.notification.severity IS 'Severity: info, warning or alert.';
COMMENT ON COLUMN ops.notification.title IS 'Title.';
COMMENT ON COLUMN ops.notification.body IS 'Body text.';
COMMENT ON COLUMN ops.notification.link IS 'App path that the notification opens. Only a path in the app.';
COMMENT ON COLUMN ops.notification.refs IS 'Record links as JSON ids.';
COMMENT ON COLUMN ops.notification.created_at IS 'Time when the notification was created.';
COMMENT ON COLUMN ops.notification.read_at IS 'Time when the user read it.';

CREATE TABLE ops.push_subscription (
  id               bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  user_id          int NOT NULL REFERENCES auth.app_user(id) ON DELETE CASCADE,
  platform         text NOT NULL DEFAULT 'web' CHECK (platform IN ('web', 'android', 'ios')),
  endpoint         text NOT NULL UNIQUE CHECK (endpoint ~ '^https://' OR platform <> 'web'),
  p256dh           text,
  auth_secret      text,
  device_label     text CHECK (length(device_label) <= 120),
  created_at       timestamptz NOT NULL DEFAULT now(),
  last_success_at  timestamptz,
  failure_count    smallint NOT NULL DEFAULT 0,
  disabled_at      timestamptz,
  CHECK (platform <> 'web' OR (p256dh IS NOT NULL AND auth_secret IS NOT NULL))
);
COMMENT ON TABLE ops.push_subscription IS 'Push targets of each user. The explorer and query_data cannot read the key columns.';
COMMENT ON COLUMN ops.push_subscription.id IS 'Row id.';
COMMENT ON COLUMN ops.push_subscription.user_id IS 'User of the device.';
COMMENT ON COLUMN ops.push_subscription.platform IS 'Platform: web, android or ios.';
COMMENT ON COLUMN ops.push_subscription.endpoint IS 'Web Push endpoint URL, or the native device token.';
COMMENT ON COLUMN ops.push_subscription.p256dh IS 'Web Push public key of the browser.';
COMMENT ON COLUMN ops.push_subscription.auth_secret IS 'Web Push auth secret of the browser.';
COMMENT ON COLUMN ops.push_subscription.device_label IS 'Device label that the user sees.';
COMMENT ON COLUMN ops.push_subscription.created_at IS 'Time of the subscription.';
COMMENT ON COLUMN ops.push_subscription.last_success_at IS 'Time of the last successful push.';
COMMENT ON COLUMN ops.push_subscription.failure_count IS 'Failed pushes in sequence.';
COMMENT ON COLUMN ops.push_subscription.disabled_at IS 'Time when the worker disabled the target.';

CREATE TABLE ops.outbox (
  id               bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  channel          text NOT NULL CHECK (channel IN ('push', 'mail', 'notice')),
  user_id          int REFERENCES auth.app_user(id) ON DELETE CASCADE,
  payload          jsonb NOT NULL,
  dedupe_key       text UNIQUE,
  state            text NOT NULL DEFAULT 'pending' CHECK (state IN ('pending', 'sent', 'failed', 'dead')),
  attempts         smallint NOT NULL DEFAULT 0,
  next_attempt_at  timestamptz NOT NULL DEFAULT now(),
  last_error       text,
  created_at       timestamptz NOT NULL DEFAULT now(),
  sent_at          timestamptz
);
CREATE INDEX outbox_pending_ix ON ops.outbox (next_attempt_at) WHERE state IN ('pending', 'failed');
COMMENT ON TABLE ops.outbox IS 'Messages that the worker must send.';
COMMENT ON COLUMN ops.outbox.id IS 'Message id.';
COMMENT ON COLUMN ops.outbox.channel IS 'Channel: push, mail or notice.';
COMMENT ON COLUMN ops.outbox.user_id IS 'Receiving user.';
COMMENT ON COLUMN ops.outbox.payload IS 'Message content as JSON.';
COMMENT ON COLUMN ops.outbox.dedupe_key IS 'Key that stops a second copy of the same message.';
COMMENT ON COLUMN ops.outbox.state IS 'State: pending, sent, failed or dead.';
COMMENT ON COLUMN ops.outbox.attempts IS 'Count of send attempts.';
COMMENT ON COLUMN ops.outbox.next_attempt_at IS 'Time of the next attempt.';
COMMENT ON COLUMN ops.outbox.last_error IS 'Error text of the last attempt, written by code.';
COMMENT ON COLUMN ops.outbox.created_at IS 'Time when the message was queued.';
COMMENT ON COLUMN ops.outbox.sent_at IS 'Time when the message was sent.';

CREATE TABLE ops.setting (
  key         text PRIMARY KEY CHECK (key ~ '^[a-z][a-z0-9_.]{0,79}$'),
  value       jsonb NOT NULL,
  updated_at  timestamptz NOT NULL DEFAULT now(),
  updated_by  text NOT NULL
);
COMMENT ON TABLE ops.setting IS 'App settings. A secret never goes in this table. Secrets are in auth.secret.';
COMMENT ON COLUMN ops.setting.key IS 'Setting key, for example egress.global_pause.';
COMMENT ON COLUMN ops.setting.value IS 'Setting value as JSON. A Pydantic model validates it.';
COMMENT ON COLUMN ops.setting.updated_at IS 'Time of the last change.';
COMMENT ON COLUMN ops.setting.updated_by IS 'Actor text of the last change.';

CREATE TABLE ops.backup_log (
  id            bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  kind          text NOT NULL CHECK (kind IN ('dump', 'restore_test', 'prune')),
  target        text NOT NULL CHECK (target IN ('local', 'r2', 's3_mock', 'scratch')),
  started_at    timestamptz NOT NULL DEFAULT now(),
  finished_at   timestamptz,
  outcome       text CHECK (outcome IN ('ok', 'error')),
  file_name     text,
  size_bytes    bigint CHECK (size_bytes >= 0),
  sha256        text CHECK (sha256 ~ '^[0-9a-f]{64}$'),
  row_counts    jsonb,
  error         text
);
CREATE INDEX backup_log_started_ix ON ops.backup_log (started_at DESC);
COMMENT ON TABLE ops.backup_log IS 'Results of the backups, the restore tests and the prune steps.';
COMMENT ON COLUMN ops.backup_log.id IS 'Row id.';
COMMENT ON COLUMN ops.backup_log.kind IS 'Step: dump, restore_test or prune.';
COMMENT ON COLUMN ops.backup_log.target IS 'Target: local, r2, s3_mock or scratch.';
COMMENT ON COLUMN ops.backup_log.started_at IS 'Start time.';
COMMENT ON COLUMN ops.backup_log.finished_at IS 'End time.';
COMMENT ON COLUMN ops.backup_log.outcome IS 'Result: ok or error.';
COMMENT ON COLUMN ops.backup_log.file_name IS 'File name of the dump.';
COMMENT ON COLUMN ops.backup_log.size_bytes IS 'File size in bytes.';
COMMENT ON COLUMN ops.backup_log.sha256 IS 'SHA-256 of the file as hex text.';
COMMENT ON COLUMN ops.backup_log.row_counts IS 'Row counts for each table, for a restore test.';
COMMENT ON COLUMN ops.backup_log.error IS 'Error text, written by the script.';

CREATE TABLE ops.home_ip_log (
  id          bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  checked_at  timestamptz NOT NULL DEFAULT now(),
  ip          inet NOT NULL,
  changed     boolean NOT NULL,
  method      text NOT NULL
);
COMMENT ON TABLE ops.home_ip_log IS 'Public address of the home network at each check.';
COMMENT ON COLUMN ops.home_ip_log.id IS 'Row id.';
COMMENT ON COLUMN ops.home_ip_log.checked_at IS 'Time of the check.';
COMMENT ON COLUMN ops.home_ip_log.ip IS 'Public address.';
COMMENT ON COLUMN ops.home_ip_log.changed IS 'True if the address differs from the previous check.';
COMMENT ON COLUMN ops.home_ip_log.method IS 'Check method, for example the service that returned the address.';

CREATE TABLE ops.geocode_cache (
  geocoder    text NOT NULL,
  query_norm  text NOT NULL,
  geom        geography(Point, 4326),
  result      jsonb,
  created_at  timestamptz NOT NULL DEFAULT now(),
  expires_at  timestamptz,
  PRIMARY KEY (geocoder, query_norm)
);
COMMENT ON TABLE ops.geocode_cache IS 'Cache of geocoder results. A repeated query sends no request.';
COMMENT ON COLUMN ops.geocode_cache.geocoder IS 'Geocoder key.';
COMMENT ON COLUMN ops.geocode_cache.query_norm IS 'Normalized query text.';
COMMENT ON COLUMN ops.geocode_cache.geom IS 'Result point. Null if the geocoder found nothing.';
COMMENT ON COLUMN ops.geocode_cache.result IS 'Other result values as JSON.';
COMMENT ON COLUMN ops.geocode_cache.created_at IS 'Time of the request.';
COMMENT ON COLUMN ops.geocode_cache.expires_at IS 'Time when the row expires. Null means no expiry.';

CREATE TABLE ops.table_meta (
  schema_name       text NOT NULL,
  table_name        text NOT NULL,
  label             text,
  hidden_columns    text[] NOT NULL DEFAULT '{}',
  readonly_columns  text[] NOT NULL DEFAULT '{}',
  map_column        text,
  default_sort      text,
  updated_at        timestamptz NOT NULL DEFAULT now(),
  updated_by        text NOT NULL,
  PRIMARY KEY (schema_name, table_name),
  CHECK (schema_name IN ('core', 'raw', 'jobs', 'ops'))
);
COMMENT ON TABLE ops.table_meta IS 'Explorer settings for each table.';
COMMENT ON COLUMN ops.table_meta.schema_name IS 'Schema of the table. The schema auth is not allowed.';
COMMENT ON COLUMN ops.table_meta.table_name IS 'Table name.';
COMMENT ON COLUMN ops.table_meta.label IS 'Display label.';
COMMENT ON COLUMN ops.table_meta.hidden_columns IS 'Columns that the explorer does not show.';
COMMENT ON COLUMN ops.table_meta.readonly_columns IS 'Columns that the explorer does not let a person edit.';
COMMENT ON COLUMN ops.table_meta.map_column IS 'Geometry column for "Show this table on the map".';
COMMENT ON COLUMN ops.table_meta.default_sort IS 'Default sort column.';
COMMENT ON COLUMN ops.table_meta.updated_at IS 'Time of the last change.';
COMMENT ON COLUMN ops.table_meta.updated_by IS 'Actor text of the last change.';

-- Grants. The explorer can view ops, but it cannot read the push keys.
GRANT SELECT, INSERT, UPDATE ON ops.notification TO scout_app, scout_worker;
GRANT DELETE ON ops.notification TO scout_worker;
GRANT SELECT ON ops.notification TO scout_explorer;

GRANT SELECT, INSERT, UPDATE, DELETE ON ops.push_subscription TO scout_app;
GRANT SELECT, UPDATE ON ops.push_subscription TO scout_worker;
GRANT SELECT (id, user_id, platform, device_label, created_at, last_success_at, failure_count, disabled_at)
  ON ops.push_subscription TO scout_explorer;

GRANT SELECT, INSERT, UPDATE ON ops.outbox TO scout_app;
GRANT SELECT, INSERT, UPDATE, DELETE ON ops.outbox TO scout_worker;
GRANT SELECT ON ops.outbox TO scout_explorer;

GRANT SELECT, INSERT, UPDATE ON ops.setting TO scout_app;
GRANT SELECT ON ops.setting TO scout_worker, scout_explorer;

GRANT SELECT ON ops.backup_log TO scout_app, scout_explorer;
GRANT SELECT, INSERT, UPDATE ON ops.backup_log TO scout_worker;

GRANT SELECT ON ops.home_ip_log TO scout_app, scout_explorer;
GRANT SELECT, INSERT ON ops.home_ip_log TO scout_worker;

GRANT SELECT ON ops.geocode_cache TO scout_app, scout_explorer;
GRANT SELECT, INSERT, UPDATE, DELETE ON ops.geocode_cache TO scout_worker;

GRANT SELECT, INSERT, UPDATE ON ops.table_meta TO scout_app;
GRANT SELECT ON ops.table_meta TO scout_worker, scout_explorer;

RESET ROLE;

-- migrate:down
SET LOCAL ROLE scout_owner;
DROP TABLE ops.table_meta, ops.geocode_cache, ops.home_ip_log, ops.backup_log, ops.setting,
  ops.outbox, ops.push_subscription, ops.notification;
RESET ROLE;
