-- migrate:up
-- Work package P0-03. Provenance core, providers, schedules, areas, the audit log and change sets
-- (proposal-data-first.md sections 3.3 to 3.5, PLAN.md sections 4.3 and 4.4).
SET LOCAL ROLE scout_owner;

-- Helper: add the standard provenance columns of proposal-data-first.md section 3.3 to a table,
-- with a comment on each column. Only scout_owner can run it. Later migrations use it too.
CREATE FUNCTION ops.add_provenance_columns(p_table regclass) RETURNS void
LANGUAGE plpgsql SET search_path = pg_catalog AS $fn$
DECLARE
  c record;
BEGIN
  EXECUTE format($sql$ALTER TABLE %s
    ADD COLUMN source_id     smallint    NOT NULL REFERENCES core.source(id),
    ADD COLUMN first_seen_at timestamptz NOT NULL DEFAULT now(),
    ADD COLUMN last_seen_at  timestamptz NOT NULL DEFAULT now(),
    ADD COLUMN last_run_id   bigint      REFERENCES jobs.run(id),
    ADD COLUMN created_at    timestamptz NOT NULL DEFAULT now(),
    ADD COLUMN updated_at    timestamptz NOT NULL DEFAULT now(),
    ADD COLUMN created_by    text        NOT NULL,
    ADD COLUMN updated_by    text        NOT NULL,
    ADD COLUMN field_source  jsonb       NOT NULL DEFAULT '{}',
    ADD COLUMN locked_fields text[]      NOT NULL DEFAULT '{}',
    ADD COLUMN hidden_at     timestamptz,
    ADD COLUMN hidden_by     text$sql$, p_table);
  FOR c IN SELECT * FROM (VALUES
    ('source_id',     'Source that created the row (core.source).'),
    ('first_seen_at', 'Time when a source or a person first supplied the row.'),
    ('last_seen_at',  'Time of the last sighting in a source. A pull with no change updates only this time.'),
    ('last_run_id',   'Last run that saw the row (jobs.run).'),
    ('created_at',    'Time when the row was created.'),
    ('updated_at',    'Time of the last change to a data column.'),
    ('created_by',    'Actor text of the creator: connector:<slug>, user:<id>, ai:<user id>:<client> or migration:legacy.'),
    ('updated_by',    'Actor text of the last change.'),
    ('field_source',  'Column name to source id of the current value. The merge step uses it with trust_rank.'),
    ('locked_fields', 'Columns that a person or an approved AI change set. A connector never replaces them.'),
    ('hidden_at',     'Time when a person or the AI hid the row. A hidden row stays hidden after the next pull.'),
    ('hidden_by',     'Actor text of the person or AI that hid the row.')
  ) AS v(col, txt) LOOP
    EXECUTE format('COMMENT ON COLUMN %s.%I IS %L', p_table, c.col, c.txt);
  END LOOP;
END $fn$;
REVOKE ALL ON FUNCTION ops.add_provenance_columns(regclass) FROM PUBLIC;
COMMENT ON FUNCTION ops.add_provenance_columns(regclass) IS 'Adds the standard provenance columns and their comments to a table. For migrations only.';

-- Providers and schedules ------------------------------------------------------------------------

CREATE TABLE jobs.provider (
  key                    text PRIMARY KEY CHECK (key ~ '^[a-z0-9][a-z0-9_-]{0,63}$'),
  name                   text NOT NULL,
  enabled                boolean NOT NULL DEFAULT false,
  egress_class           text NOT NULL DEFAULT 'direct' CHECK (egress_class IN ('direct', 'unblocker_api', 'relay_only')),
  hosts                  text[] NOT NULL DEFAULT '{}',
  path_prefixes          text[] NOT NULL DEFAULT '{}',
  min_gap_ms             int NOT NULL DEFAULT 2000 CHECK (min_gap_ms >= 0),
  daily_request_budget   int CHECK (daily_request_budget >= 0),
  monthly_request_limit  int CHECK (monthly_request_limit >= 0),
  monthly_cap_usd        numeric(8,2) CHECK (monthly_cap_usd >= 0),
  cost_per_request_usd   numeric(10,6) NOT NULL DEFAULT 0 CHECK (cost_per_request_usd >= 0),
  block_count            smallint NOT NULL DEFAULT 0,
  paused_until           timestamptz,
  pause_reason           text,
  created_at             timestamptz NOT NULL DEFAULT now(),
  updated_at             timestamptz NOT NULL DEFAULT now()
);
COMMENT ON TABLE jobs.provider IS 'One row for each outbound data provider. The egress module reads the allowlist and the budget from this row.';
COMMENT ON COLUMN jobs.provider.key IS 'Provider key, for example realtyapi-redfin.';
COMMENT ON COLUMN jobs.provider.name IS 'Display name.';
COMMENT ON COLUMN jobs.provider.enabled IS 'True if the provider can send requests. Default after install: false.';
COMMENT ON COLUMN jobs.provider.egress_class IS 'Egress class: direct, unblocker_api or relay_only.';
COMMENT ON COLUMN jobs.provider.hosts IS 'Allowed hosts. The deny list in code always wins.';
COMMENT ON COLUMN jobs.provider.path_prefixes IS 'Allowed path prefixes. An empty list allows each path on the hosts.';
COMMENT ON COLUMN jobs.provider.min_gap_ms IS 'Minimum gap between two requests to one host, in milliseconds.';
COMMENT ON COLUMN jobs.provider.daily_request_budget IS 'Maximum requests each day. Null means no daily limit.';
COMMENT ON COLUMN jobs.provider.monthly_request_limit IS 'Maximum requests each month. Null means no monthly limit.';
COMMENT ON COLUMN jobs.provider.monthly_cap_usd IS 'Monthly cost cap in USD for a paid source. Code also applies a hard ceiling.';
COMMENT ON COLUMN jobs.provider.cost_per_request_usd IS 'Cost of one request in USD.';
COMMENT ON COLUMN jobs.provider.block_count IS 'Count of blocks (HTTP 403 or 429) in sequence. Three blocks disable the provider.';
COMMENT ON COLUMN jobs.provider.paused_until IS 'The provider sends no request before this time.';
COMMENT ON COLUMN jobs.provider.pause_reason IS 'Reason for the pause or the disable, written by code.';
COMMENT ON COLUMN jobs.provider.created_at IS 'Time when the row was created.';
COMMENT ON COLUMN jobs.provider.updated_at IS 'Time of the last change.';

CREATE TABLE core.source (
  id             smallint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  slug           text NOT NULL UNIQUE CHECK (slug ~ '^[a-z0-9][a-z0-9_-]{0,63}$'),
  name           text NOT NULL,
  kind           text NOT NULL CHECK (kind IN ('api', 'feed', 'file', 'mail', 'ai', 'user', 'import')),
  provider_key   text REFERENCES jobs.provider(key),
  licence        text,
  attribution    text,
  terms_url      text CHECK (terms_url ~ '^https?://'),
  storage_rule   text NOT NULL DEFAULT 'store' CHECK (storage_rule IN ('store', 'id_only', 'expire')),
  retention_days int CHECK (retention_days > 0),
  trust_rank     smallint NOT NULL DEFAULT 50,
  CHECK ((storage_rule = 'expire') = (retention_days IS NOT NULL))
);
COMMENT ON TABLE core.source IS 'One row for each data source: connectors, persons, AI clients and the legacy import.';
COMMENT ON COLUMN core.source.id IS 'Source id.';
COMMENT ON COLUMN core.source.slug IS 'Source slug, for example realtyapi-redfin, user, ai-claude or legacy-redfin.';
COMMENT ON COLUMN core.source.name IS 'Display name.';
COMMENT ON COLUMN core.source.kind IS 'Source kind: api, feed, file, mail, ai, user or import.';
COMMENT ON COLUMN core.source.provider_key IS 'Provider that fetches the data. Null for ai, user and import sources.';
COMMENT ON COLUMN core.source.licence IS 'Licence of the data.';
COMMENT ON COLUMN core.source.attribution IS 'Attribution text. The UI shows it next to the data.';
COMMENT ON COLUMN core.source.terms_url IS 'URL of the terms of use.';
COMMENT ON COLUMN core.source.storage_rule IS 'Storage rule: store, id_only or expire.';
COMMENT ON COLUMN core.source.retention_days IS 'Days to keep a record. Only for storage_rule expire.';
COMMENT ON COLUMN core.source.trust_rank IS 'Merge priority. A low number wins.';

INSERT INTO core.source (slug, name, kind, trust_rank) VALUES
  ('user',          'Person in the Scout app',            'user',   10),
  ('ai-claude',     'Claude through the Scout MCP server', 'ai',     30),
  ('ai-gemini',     'Gemini through the Scout MCP server', 'ai',     30),
  ('ai-mcp-other',  'Other MCP client',                    'ai',     35),
  ('ai-scout',      'Scout AI (parser and chat)',          'ai',     30),
  ('ai-agent',      'Scout cloud agent',                   'ai',     40),
  ('legacy-redfin', 'Legacy import: Redfin rows',          'import', 90),
  ('legacy-zillow', 'Legacy import: Zillow rows',          'import', 90),
  ('legacy-osm',    'Legacy import: OpenStreetMap rows',   'import', 90),
  ('legacy-recgov', 'Legacy import: Recreation.gov rows',  'import', 90),
  ('legacy-jsonld', 'Legacy import: JSON-LD event rows',   'import', 90),
  ('legacy-news',   'Legacy import: news rows',            'import', 90);

-- Areas ------------------------------------------------------------------------------------------

CREATE TABLE core.area (
  id              int GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  slug            text NOT NULL UNIQUE CHECK (slug ~ '^[a-z0-9][a-z0-9-]{0,79}$'),
  name            text NOT NULL,
  kind            text NOT NULL CHECK (kind IN ('region', 'county', 'city', 'township', 'zip', 'neighborhood', 'district', 'group', 'custom')),
  region          text NOT NULL CHECK (region IN ('utah', 'boise')),
  parent_id       int REFERENCES core.area(id),
  geom            geography(MultiPolygon, 4326) NOT NULL,
  label_point     geography(Point, 4326) GENERATED ALWAYS AS (ST_PointOnSurface(geom::geometry)::geography) STORED,
  tz              text NOT NULL DEFAULT 'America/Denver',
  collect         boolean NOT NULL DEFAULT false,
  compare_default boolean NOT NULL DEFAULT false,
  block_m         real CHECK (block_m > 0),
  is_rule_area    boolean NOT NULL DEFAULT false,
  CHECK (NOT is_rule_area OR (kind = 'group' AND block_m IS NOT NULL))
);
CREATE INDEX area_geom_gix ON core.area USING gist (geom);
CREATE INDEX area_rule_gix ON core.area USING gist (geom) WHERE is_rule_area;
COMMENT ON TABLE core.area IS 'Areas as polygons: counties, cities, townships, ZIP areas, neighborhoods, groups and rule areas.';
COMMENT ON COLUMN core.area.id IS 'Area id.';
COMMENT ON COLUMN core.area.slug IS 'Stable key, for example ut-salt-lake-county or id-boise-southeast.';
COMMENT ON COLUMN core.area.name IS 'Display name.';
COMMENT ON COLUMN core.area.kind IS 'Area kind: region, county, city, township, zip, neighborhood, district, group or custom.';
COMMENT ON COLUMN core.area.region IS 'Region: utah or boise.';
COMMENT ON COLUMN core.area.parent_id IS 'Parent area, for example the county of a city.';
COMMENT ON COLUMN core.area.geom IS 'Area polygon (WGS 84).';
COMMENT ON COLUMN core.area.label_point IS 'Label point. PostgreSQL calculates it from the polygon.';
COMMENT ON COLUMN core.area.tz IS 'Time zone of the area.';
COMMENT ON COLUMN core.area.collect IS 'True if the connectors pull data for this area.';
COMMENT ON COLUMN core.area.compare_default IS 'True if the compare view shows this area by default.';
COMMENT ON COLUMN core.area.block_m IS 'The "1 block" distance of a rule area, in meters (subsystem-area-intel.md 7.3).';
COMMENT ON COLUMN core.area.is_rule_area IS 'True only on the rule-area rows of the cluster rule. These rows do not overlap.';

CREATE TABLE core.area_external_id (
  area_id     int NOT NULL REFERENCES core.area(id) ON DELETE CASCADE,
  source_id   smallint NOT NULL REFERENCES core.source(id),
  external_id text NOT NULL,
  PRIMARY KEY (source_id, external_id)
);
CREATE INDEX area_external_id_area_ix ON core.area_external_id (area_id);
COMMENT ON TABLE core.area_external_id IS 'Ids that a source uses for an area, for example a Redfin region id or a Census GEOID.';
COMMENT ON COLUMN core.area_external_id.area_id IS 'Area (core.area).';
COMMENT ON COLUMN core.area_external_id.source_id IS 'Source that uses the id.';
COMMENT ON COLUMN core.area_external_id.external_id IS 'Id of the area in the source.';

CREATE TABLE jobs.schedule (
  id            bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  kind          text NOT NULL CHECK (kind ~ '^[a-z0-9_.]{1,64}$'),
  provider_key  text REFERENCES jobs.provider(key),
  area_id       int REFERENCES core.area(id),
  params        jsonb NOT NULL DEFAULT '{}',
  run_interval  interval NOT NULL CHECK (run_interval >= interval '1 minute'),
  enabled       boolean NOT NULL DEFAULT false,
  next_due_at   timestamptz,
  last_run_at   timestamptz,
  created_at    timestamptz NOT NULL DEFAULT now(),
  updated_at    timestamptz NOT NULL DEFAULT now(),
  UNIQUE NULLS NOT DISTINCT (kind, area_id)
);
COMMENT ON TABLE jobs.schedule IS 'Job schedules. One row for each job kind and area.';
COMMENT ON COLUMN jobs.schedule.id IS 'Schedule id.';
COMMENT ON COLUMN jobs.schedule.kind IS 'Job kind, for example listings.pull.';
COMMENT ON COLUMN jobs.schedule.provider_key IS 'Provider of the job, if the job sends requests.';
COMMENT ON COLUMN jobs.schedule.area_id IS 'Area of the job. Null for a job with no area.';
COMMENT ON COLUMN jobs.schedule.params IS 'Job parameters. A Pydantic model validates them.';
COMMENT ON COLUMN jobs.schedule.run_interval IS 'Time between two runs.';
COMMENT ON COLUMN jobs.schedule.enabled IS 'True if the scheduler starts this job. Default: false.';
COMMENT ON COLUMN jobs.schedule.next_due_at IS 'Next time the job is due.';
COMMENT ON COLUMN jobs.schedule.last_run_at IS 'Time of the last start.';
COMMENT ON COLUMN jobs.schedule.created_at IS 'Time when the row was created.';
COMMENT ON COLUMN jobs.schedule.updated_at IS 'Time of the last change.';

CREATE TABLE jobs.run (
  id              bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  source_id       smallint REFERENCES core.source(id),
  schedule_id     bigint REFERENCES jobs.schedule(id),
  area_id         int REFERENCES core.area(id),
  kind            text NOT NULL CHECK (kind IN ('pull', 'reprocess', 'enrich', 'import', 'deliver')),
  requested_by    text NOT NULL,
  started_at      timestamptz NOT NULL DEFAULT now(),
  finished_at     timestamptz,
  outcome         text CHECK (outcome IN ('ok', 'error', 'blocked', 'budget', 'timeout')),
  complete_pull   boolean NOT NULL DEFAULT false,
  requests_made   int NOT NULL DEFAULT 0,
  cost_usd        numeric(8,4) NOT NULL DEFAULT 0,
  records_seen    int NOT NULL DEFAULT 0,
  records_changed int NOT NULL DEFAULT 0,
  rows_created    int NOT NULL DEFAULT 0,
  rows_updated    int NOT NULL DEFAULT 0,
  rejects         int NOT NULL DEFAULT 0,
  error           text
);
CREATE INDEX run_source_ix ON jobs.run (source_id, started_at DESC);
COMMENT ON TABLE jobs.run IS 'One row for each job run: time, request count, cost and result.';
COMMENT ON COLUMN jobs.run.id IS 'Run id.';
COMMENT ON COLUMN jobs.run.source_id IS 'Source of the run.';
COMMENT ON COLUMN jobs.run.schedule_id IS 'Schedule that started the run. Null for a manual run.';
COMMENT ON COLUMN jobs.run.area_id IS 'Area of the run.';
COMMENT ON COLUMN jobs.run.kind IS 'Run kind: pull, reprocess, enrich, import or deliver.';
COMMENT ON COLUMN jobs.run.requested_by IS 'schedule, or the actor text of the person that started the run.';
COMMENT ON COLUMN jobs.run.started_at IS 'Start time.';
COMMENT ON COLUMN jobs.run.finished_at IS 'End time. Null while the run continues.';
COMMENT ON COLUMN jobs.run.outcome IS 'Result: ok, error, blocked, budget or timeout.';
COMMENT ON COLUMN jobs.run.complete_pull IS 'True only if the source returned the full set. Only a complete pull can count a miss.';
COMMENT ON COLUMN jobs.run.requests_made IS 'Count of outbound requests.';
COMMENT ON COLUMN jobs.run.cost_usd IS 'Cost of the run in USD.';
COMMENT ON COLUMN jobs.run.records_seen IS 'Count of source records seen.';
COMMENT ON COLUMN jobs.run.records_changed IS 'Count of source records with a changed hash.';
COMMENT ON COLUMN jobs.run.rows_created IS 'Count of canonical rows created.';
COMMENT ON COLUMN jobs.run.rows_updated IS 'Count of canonical rows changed.';
COMMENT ON COLUMN jobs.run.rejects IS 'Count of records that the parser rejected.';
COMMENT ON COLUMN jobs.run.error IS 'Error text written by code. It holds no key and no query text.';

SELECT ops.add_provenance_columns('core.area');

-- MCP call log and raw records -------------------------------------------------------------------

CREATE TABLE ops.mcp_call (
  id               bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  at               timestamptz NOT NULL DEFAULT now(),
  user_id          int REFERENCES auth.app_user(id),
  oauth_client_id  int REFERENCES auth.oauth_client(id),
  client_kind      text NOT NULL CHECK (client_kind IN ('claude', 'gemini', 'mcp_other', 'agent')),
  endpoint         text NOT NULL CHECK (endpoint IN ('mcp', 'mcp_agent')),
  tool             text NOT NULL CHECK (tool ~ '^[a-z][a-z0-9_]{0,63}$'),
  status           text NOT NULL CHECK (status IN ('ok', 'error', 'refused', 'rate_limited', 'forbidden')),
  error_code       text CHECK (error_code ~ '^[a-z][a-z0-9_]{0,63}$'),
  duration_ms      int CHECK (duration_ms >= 0),
  result_bytes     int CHECK (result_bytes >= 0),
  result_rows      int CHECK (result_rows >= 0)
);
CREATE INDEX mcp_call_user_at_ix ON ops.mcp_call (user_id, at DESC);
COMMENT ON TABLE ops.mcp_call IS 'Security and audit log of each MCP call. It stores no free text from the tool arguments. It is not an input of the journal or the profile.';
COMMENT ON COLUMN ops.mcp_call.id IS 'Call id.';
COMMENT ON COLUMN ops.mcp_call.at IS 'Time of the call.';
COMMENT ON COLUMN ops.mcp_call.user_id IS 'Scout user of the token.';
COMMENT ON COLUMN ops.mcp_call.oauth_client_id IS 'OAuth client of the token.';
COMMENT ON COLUMN ops.mcp_call.client_kind IS 'AI client kind from the OAuth client row: claude, gemini, mcp_other or agent.';
COMMENT ON COLUMN ops.mcp_call.endpoint IS 'MCP path: mcp (couple) or mcp_agent (cloud agents).';
COMMENT ON COLUMN ops.mcp_call.tool IS 'Tool name.';
COMMENT ON COLUMN ops.mcp_call.status IS 'Result: ok, error, refused, rate_limited or forbidden.';
COMMENT ON COLUMN ops.mcp_call.error_code IS 'Error code from code, for example daily_limit. Never text from the arguments.';
COMMENT ON COLUMN ops.mcp_call.duration_ms IS 'Duration of the call in milliseconds.';
COMMENT ON COLUMN ops.mcp_call.result_bytes IS 'Size of the result in bytes.';
COMMENT ON COLUMN ops.mcp_call.result_rows IS 'Count of rows in the result.';

CREATE TABLE raw.record (
  id            bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  source_id     smallint NOT NULL REFERENCES core.source(id),
  external_id   text NOT NULL,
  content_hash  bytea NOT NULL,
  payload       jsonb,
  payload_text  text,
  source_url    text,
  first_run_id  bigint REFERENCES jobs.run(id),
  last_run_id   bigint REFERENCES jobs.run(id),
  mcp_call_id   bigint REFERENCES ops.mcp_call(id),
  first_seen_at timestamptz NOT NULL DEFAULT now(),
  last_seen_at  timestamptz NOT NULL DEFAULT now(),
  is_current    boolean NOT NULL DEFAULT true,
  entity_type   text CHECK (entity_type IN ('listing', 'place', 'event', 'news_item', 'area', 'ref_feature', 'market_stat', 'submission')),
  entity_id     bigint,
  parse_status  text NOT NULL DEFAULT 'ok' CHECK (parse_status IN ('ok', 'reject', 'skipped')),
  parse_error   text,
  expires_at    timestamptz,
  CHECK (payload IS NOT NULL OR payload_text IS NOT NULL)
);
CREATE UNIQUE INDEX raw_record_current_ux ON raw.record (source_id, external_id) WHERE is_current;
CREATE INDEX raw_record_entity_ix ON raw.record (entity_type, entity_id);
CREATE INDEX raw_record_expires_ix ON raw.record (expires_at) WHERE expires_at IS NOT NULL;
COMMENT ON TABLE raw.record IS 'Raw source records, stored before the parse step. A changed hash adds a row. Records are immutable for the explorer.';
COMMENT ON COLUMN raw.record.id IS 'Record id.';
COMMENT ON COLUMN raw.record.source_id IS 'Source of the record.';
COMMENT ON COLUMN raw.record.external_id IS 'Id that the source uses, for example redfin:<propertyId>.';
COMMENT ON COLUMN raw.record.content_hash IS 'SHA-256 of the normalized payload.';
COMMENT ON COLUMN raw.record.payload IS 'JSON source record, or the arguments of an AI tool call.';
COMMENT ON COLUMN raw.record.payload_text IS 'Text source record: iCal event, RSS item or CSV row.';
COMMENT ON COLUMN raw.record.source_url IS 'URL of the record in the source. Plain text only. The server never fetches a portal URL.';
COMMENT ON COLUMN raw.record.first_run_id IS 'First run that saw the record. Null for a record from a person or an AI.';
COMMENT ON COLUMN raw.record.last_run_id IS 'Last run that saw the record.';
COMMENT ON COLUMN raw.record.mcp_call_id IS 'MCP call that supplied the record, for a record from an AI tool call.';
COMMENT ON COLUMN raw.record.first_seen_at IS 'Time of the first sighting.';
COMMENT ON COLUMN raw.record.last_seen_at IS 'Time of the last sighting with the same hash.';
COMMENT ON COLUMN raw.record.is_current IS 'True for the newest record of the source and external id.';
COMMENT ON COLUMN raw.record.entity_type IS 'Type of the canonical row that the record supplies.';
COMMENT ON COLUMN raw.record.entity_id IS 'Id of the canonical row that the record supplies.';
COMMENT ON COLUMN raw.record.parse_status IS 'Parse result: ok, reject or skipped. A rejected record stays.';
COMMENT ON COLUMN raw.record.parse_error IS 'Reason for a reject or a skip.';
COMMENT ON COLUMN raw.record.expires_at IS 'Delete time for a source with storage_rule expire.';

CREATE TABLE jobs.request_log (
  id            bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  at            timestamptz NOT NULL DEFAULT now(),
  container     text NOT NULL CHECK (container IN ('app', 'worker', 'mail')),
  provider_key  text REFERENCES jobs.provider(key),
  run_id        bigint REFERENCES jobs.run(id),
  host          text NOT NULL,
  method        text NOT NULL CHECK (method IN ('GET', 'HEAD', 'POST', 'PUT', 'PATCH', 'DELETE')),
  status_code   smallint,
  bytes         int CHECK (bytes >= 0),
  duration_ms   int CHECK (duration_ms >= 0),
  outcome       text NOT NULL CHECK (outcome IN ('ok', 'http_error', 'network_error', 'timeout', 'denied', 'budget', 'paused'))
);
CREATE INDEX request_log_at_ix ON jobs.request_log (at);
CREATE INDEX request_log_provider_ix ON jobs.request_log (provider_key, at);
COMMENT ON TABLE jobs.request_log IS 'Ledger of each outbound request and each refused request. It stores no path, no query text and no key.';
COMMENT ON COLUMN jobs.request_log.id IS 'Row id.';
COMMENT ON COLUMN jobs.request_log.at IS 'Time of the request.';
COMMENT ON COLUMN jobs.request_log.container IS 'Container that sent or refused the request.';
COMMENT ON COLUMN jobs.request_log.provider_key IS 'Provider of the request. Null if no provider matched.';
COMMENT ON COLUMN jobs.request_log.run_id IS 'Run of the request.';
COMMENT ON COLUMN jobs.request_log.host IS 'Target host name.';
COMMENT ON COLUMN jobs.request_log.method IS 'HTTP method.';
COMMENT ON COLUMN jobs.request_log.status_code IS 'HTTP status code. Null if no response arrived.';
COMMENT ON COLUMN jobs.request_log.bytes IS 'Size of the response body in bytes.';
COMMENT ON COLUMN jobs.request_log.duration_ms IS 'Duration in milliseconds.';
COMMENT ON COLUMN jobs.request_log.outcome IS 'Result: ok, http_error, network_error, timeout, denied, budget or paused.';

-- Change sets and audit log ----------------------------------------------------------------------

CREATE TABLE ops.change_set (
  id             bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  actor          text NOT NULL,
  origin         text NOT NULL CHECK (origin IN ('ui', 'explorer', 'mcp', 'parser', 'agent', 'migration')),
  submission_id  bigint,
  created_at     timestamptz NOT NULL DEFAULT now(),
  undone_at      timestamptz,
  undone_by      text,
  CHECK ((undone_at IS NULL) = (undone_by IS NULL))
);
COMMENT ON TABLE ops.change_set IS 'A group of changes that one undo reverses. Each applied submission is one change set.';
COMMENT ON COLUMN ops.change_set.id IS 'Change set id.';
COMMENT ON COLUMN ops.change_set.actor IS 'Actor text of the change.';
COMMENT ON COLUMN ops.change_set.origin IS 'Origin: ui, explorer, mcp, parser, agent or migration.';
COMMENT ON COLUMN ops.change_set.submission_id IS 'Submission that gave the change set (core.submission).';
COMMENT ON COLUMN ops.change_set.created_at IS 'Time of the change.';
COMMENT ON COLUMN ops.change_set.undone_at IS 'Time of the undo. Null if the change is active.';
COMMENT ON COLUMN ops.change_set.undone_by IS 'Actor text of the undo.';

CREATE TABLE ops.audit_log (
  id             bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  at             timestamptz NOT NULL DEFAULT now(),
  actor          text NOT NULL,
  channel        text NOT NULL CHECK (channel IN ('connector', 'ui', 'explorer', 'mcp', 'parser', 'agent', 'migration', 'job')),
  route          text,
  table_name     text NOT NULL CHECK (table_name ~ '^[a-z_][a-z0-9_]*\.[a-z_][a-z0-9_]*$'),
  row_id         text NOT NULL,
  action         text NOT NULL CHECK (action IN ('insert', 'update', 'hide', 'unhide', 'undo', 'delete')),
  field          text,
  old_value      jsonb,
  new_value      jsonb,
  change_set_id  bigint REFERENCES ops.change_set(id),
  mcp_call_id    bigint REFERENCES ops.mcp_call(id),
  -- query_data can read this table. A row about a table that scout_readonly cannot read never holds a value.
  -- These tables are the schema auth, raw.record, core.submission, core.submission_item,
  -- ops.push_subscription and ops.setting (PLAN.md section 4.1).
  CONSTRAINT audit_log_no_secret_value CHECK (
    table_name !~ '^(auth\.|raw\.record$|core\.submission(_item)?$|ops\.push_subscription$|ops\.setting$)'
    OR (old_value IS NULL AND new_value IS NULL))
);
CREATE INDEX audit_log_row_ix ON ops.audit_log (table_name, row_id, at);
CREATE INDEX audit_log_change_set_ix ON ops.audit_log (change_set_id) WHERE change_set_id IS NOT NULL;
COMMENT ON TABLE ops.audit_log IS 'One row for each changed column or row action. Undo of a change set restores the old values from these rows.';
COMMENT ON COLUMN ops.audit_log.id IS 'Row id.';
COMMENT ON COLUMN ops.audit_log.at IS 'Time of the change.';
COMMENT ON COLUMN ops.audit_log.actor IS 'Actor text of the change.';
COMMENT ON COLUMN ops.audit_log.channel IS 'Channel: connector, ui, explorer, mcp, parser, agent, migration or job.';
COMMENT ON COLUMN ops.audit_log.route IS 'Tool name or API route of the change.';
COMMENT ON COLUMN ops.audit_log.table_name IS 'Changed table as schema.table.';
COMMENT ON COLUMN ops.audit_log.row_id IS 'Key of the changed row as text.';
COMMENT ON COLUMN ops.audit_log.action IS 'Action: insert, update, hide, unhide, undo or delete.';
COMMENT ON COLUMN ops.audit_log.field IS 'Changed column. Null for a row action.';
COMMENT ON COLUMN ops.audit_log.old_value IS 'Old value as JSON. Always null for the schema auth, raw.record, core.submission, core.submission_item, ops.push_subscription and ops.setting.';
COMMENT ON COLUMN ops.audit_log.new_value IS 'New value as JSON. Always null for the schema auth, raw.record, core.submission, core.submission_item, ops.push_subscription and ops.setting.';
COMMENT ON COLUMN ops.audit_log.change_set_id IS 'Change set of the change.';
COMMENT ON COLUMN ops.audit_log.mcp_call_id IS 'MCP call of the change, for a change from an AI client.';

-- Grants -----------------------------------------------------------------------------------------

GRANT SELECT, INSERT, UPDATE ON jobs.provider TO scout_app, scout_worker;
GRANT SELECT ON jobs.provider TO scout_explorer;

GRANT SELECT ON core.source TO scout_app, scout_explorer, scout_readonly;
GRANT SELECT, INSERT, UPDATE ON core.source TO scout_worker;

GRANT SELECT, INSERT, UPDATE ON core.area, core.area_external_id TO scout_app, scout_worker, scout_explorer;
GRANT DELETE ON core.area_external_id TO scout_app, scout_worker, scout_explorer;
GRANT SELECT ON core.area, core.area_external_id TO scout_readonly;

GRANT SELECT, INSERT, UPDATE, DELETE ON jobs.schedule TO scout_app;
GRANT SELECT, INSERT, UPDATE ON jobs.schedule TO scout_worker;
GRANT SELECT ON jobs.schedule TO scout_explorer;

GRANT SELECT ON jobs.run TO scout_app, scout_explorer, scout_readonly;
GRANT SELECT, INSERT, UPDATE ON jobs.run TO scout_worker;

GRANT SELECT, INSERT ON ops.mcp_call TO scout_app;
GRANT SELECT ON ops.mcp_call TO scout_worker, scout_explorer, scout_readonly;

GRANT SELECT, INSERT ON raw.record TO scout_app;
GRANT SELECT, INSERT, UPDATE, DELETE ON raw.record TO scout_worker;
GRANT SELECT ON raw.record TO scout_explorer;

GRANT SELECT, INSERT ON jobs.request_log TO scout_app, scout_worker;
GRANT SELECT ON jobs.request_log TO scout_explorer;

-- Audit rows are append-only for each role. The explorer write path adds audit rows and change sets.
GRANT SELECT, INSERT, UPDATE ON ops.change_set TO scout_app, scout_worker;
GRANT SELECT, INSERT ON ops.change_set TO scout_explorer;
GRANT SELECT, INSERT ON ops.audit_log TO scout_app, scout_worker, scout_explorer;
GRANT SELECT ON ops.audit_log TO scout_readonly;

RESET ROLE;

-- migrate:down
SET LOCAL ROLE scout_owner;
DROP TABLE ops.audit_log, ops.change_set, jobs.request_log, raw.record, ops.mcp_call;
ALTER TABLE core.area DROP COLUMN last_run_id;
DROP TABLE jobs.run, jobs.schedule, core.area_external_id, core.area, core.source, jobs.provider;
DROP FUNCTION ops.add_provenance_columns(regclass);
RESET ROLE;
