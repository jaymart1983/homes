-- migrate:up
-- Work package AI-1. Schema of the area report and the amenity clusters
-- (subsystem-area-intel.md section 6, PLAN.md sections 4.1 and 4.2).
-- This file creates these tables:
--   core.gis_layer, core.city_link, core.listing_report, core.listing_report_layer,
--   core.permit, core.activity_item, core.plan_item, core.listing_item_link,
--   core.parcel_district, core.parcel_document, core.parcel_point,
--   core.cluster_rule, core.amenity_cluster, core.amenity_cluster_place.
-- It also adds the geometry and lot columns to core.parcel (design section 6.3)
-- and four entity types to raw.record (design section 2).
-- P0-03 owns core.place with the generated column status, core.place_category and the
-- rule-area columns of core.area. This file does not change them.
-- PC-1 did not create core.permit_portal. core.city_link replaces it (kind permit_portal).
-- AI-11a owns core.listing_cluster and the cluster function.
SET LOCAL ROLE scout_owner;

-- Layer catalog -----------------------------------------------------------------------------------------

CREATE TABLE core.gis_layer (
  key           text     PRIMARY KEY CHECK (key ~ '^[a-z][a-z0-9_]{0,63}$'),
  provider_key  text     NOT NULL REFERENCES jobs.provider(key),
  parts         text[]   NOT NULL CHECK (parts <@ ARRAY['parcel', 'house_permit', 'activity', 'plan']::text[]
                                       AND cardinality(parts) > 0),
  item_table    text     NOT NULL CHECK (item_table IN ('parcel', 'parcel_district', 'parcel_document',
                                                          'permit', 'activity_item', 'plan_item')),
  item_kind     text     NOT NULL CHECK (item_kind <> ''),
  url           text     NOT NULL CHECK (url ~ '^https://[^/\s]+/\S*$'),
  area_slugs    text[]   NOT NULL CHECK (cardinality(area_slugs) > 0),
  query_mode    text     NOT NULL CHECK (query_mode IN ('radius', 'point', 'apn', 'statewide_cache')),
  out_fields    text[]   NOT NULL CHECK (cardinality(out_fields) > 0),
  strip_fields  text[]   NOT NULL DEFAULT '{}',
  where_filter  text,
  deny_ids      text[]   NOT NULL DEFAULT '{}',
  field_map     jsonb    NOT NULL CHECK (jsonb_typeof(field_map) = 'object'),
  group_field   text,
  state         text     NOT NULL DEFAULT 'active' CHECK (state IN ('active', 'stale', 'off')),
  state_note    text,
  licence_note  text,
  last_ok_at    timestamptz,
  last_error_at timestamptz,
  fail_streak   smallint NOT NULL DEFAULT 0 CHECK (fail_streak >= 0),
  -- The wildcard field list is allowed only with a strip list (design section 6.1).
  CHECK (NOT ('*' = ANY (out_fields)) OR cardinality(strip_fields) > 0),
  -- No owner, applicant or contact field can reach storage (design AI-2). The explorer edits obey it too.
  CHECK (array_to_string(out_fields, ' ') !~* 'owner|own_|care_|applicant|contact|phone|e_?mail|mgr')
);
COMMENT ON TABLE core.gis_layer IS 'One row for each GIS layer that the area report can query (subsystem-area-intel.md 6.1). Seed data from AI-2. The admin edits it in the explorer.';
COMMENT ON COLUMN core.gis_layer.key IS 'Layer key, for example udot_projects, slc_closures or ada_parcels.';
COMMENT ON COLUMN core.gis_layer.provider_key IS 'Provider of the host (jobs.provider). The egress module applies its allowlist and limits.';
COMMENT ON COLUMN core.gis_layer.parts IS 'Report parts that use the layer: parcel, house_permit, activity or plan.';
COMMENT ON COLUMN core.gis_layer.item_table IS 'Table that gets the items: parcel, parcel_district, parcel_document, permit, activity_item or plan_item.';
COMMENT ON COLUMN core.gis_layer.item_kind IS 'Value for the kind column of the item table.';
COMMENT ON COLUMN core.gis_layer.url IS 'Full layer URL. For an ArcGIS layer it ends with the layer id.';
COMMENT ON COLUMN core.gis_layer.area_slugs IS 'core.area slugs where the layer applies.';
COMMENT ON COLUMN core.gis_layer.query_mode IS 'Query mode: radius, point, apn or statewide_cache.';
COMMENT ON COLUMN core.gis_layer.out_fields IS 'Allowlist of source fields. {*} only with strip_fields. No owner or contact field.';
COMMENT ON COLUMN core.gis_layer.strip_fields IS 'Field patterns that the client removes before any storage.';
COMMENT ON COLUMN core.gis_layer.where_filter IS 'Extra where clause of the query, for example the UDOT status list.';
COMMENT ON COLUMN core.gis_layer.deny_ids IS 'Source ids that the report ignores, for example the UDOT statewide pins 18818 and 18819.';
COMMENT ON COLUMN core.gis_layer.field_map IS 'Item column to source field or expression, as a JSON object.';
COMMENT ON COLUMN core.gis_layer.group_field IS 'Source field that groups child records, for example pin (UDOT) or ParentRecordID (Boise).';
COMMENT ON COLUMN core.gis_layer.state IS 'Layer state: active, stale (the source is not current) or off (the report does not query it).';
COMMENT ON COLUMN core.gis_layer.state_note IS 'Reason for the state, for example "Newest application 2025-11-05".';
COMMENT ON COLUMN core.gis_layer.licence_note IS 'Licence and attribution note of the layer.';
COMMENT ON COLUMN core.gis_layer.last_ok_at IS 'Time of the last query with no error.';
COMMENT ON COLUMN core.gis_layer.last_error_at IS 'Time of the last query with an error.';
COMMENT ON COLUMN core.gis_layer.fail_streak IS 'Count of failed queries in sequence.';

-- Links to city and county pages. Replaces core.permit_portal of subsystem-property-context.md 4.3.
CREATE TABLE core.city_link (
  area_id        int     NOT NULL REFERENCES core.area(id),
  kind           text    NOT NULL CHECK (kind IN ('permit_portal', 'permit_report', 'agendas', 'general_plan',
                                                   'recorder_search', 'open_houses')),
  url            text    NOT NULL CHECK (url ~ '^https?://\S+$'),
  software       text,
  verified       boolean NOT NULL DEFAULT false,
  verified_on    date,
  public_search  text    CHECK (public_search IN ('yes', 'no', 'unknown')),
  search_url     text    CHECK (search_url ~ '^https?://\S+$'),
  source_url     text    CHECK (source_url ~ '^https?://\S+$'),
  note           text    CHECK (length(note) <= 2000),
  PRIMARY KEY (area_id, kind)
);
COMMENT ON TABLE core.city_link IS 'Links to city and county pages for each area: permit portal, permit reports, agendas, general plan and recorder search. The app shows each link as text. The server never fetches it.';
COMMENT ON COLUMN core.city_link.area_id IS 'Area of the city or county (core.area).';
COMMENT ON COLUMN core.city_link.kind IS 'Link kind: permit_portal, permit_report, agendas, general_plan, recorder_search or open_houses.';
COMMENT ON COLUMN core.city_link.url IS 'Page URL. For a city with no portal, the city building page.';
COMMENT ON COLUMN core.city_link.software IS 'Portal software name, for example Accela Citizen Access.';
COMMENT ON COLUMN core.city_link.verified IS 'True if a person or a research task opened the page and confirmed it.';
COMMENT ON COLUMN core.city_link.verified_on IS 'Date of the check.';
COMMENT ON COLUMN core.city_link.public_search IS 'Permit portal only: yes, no or unknown. Tells if a person can search permits with no account.';
COMMENT ON COLUMN core.city_link.search_url IS 'Direct search page of the portal, if one exists.';
COMMENT ON COLUMN core.city_link.source_url IS 'City page that names the link.';
COMMENT ON COLUMN core.city_link.note IS 'Note about the link, 2,000 characters or fewer.';

-- Report requests -------------------------------------------------------------------------------------

CREATE TABLE core.listing_report (
  id              bigint   GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  listing_id      bigint   NOT NULL REFERENCES core.listing(id) ON DELETE CASCADE,
  parts           text[]   NOT NULL CHECK (parts <@ ARRAY['parcel', 'house_permit', 'activity', 'plan']::text[]
                                         AND cardinality(parts) > 0),
  radius_m        int      NOT NULL DEFAULT 1609 CHECK (radius_m BETWEEN 100 AND 1609),
  trigger         text     NOT NULL CHECK (trigger IN ('button', 'favorite', 'ai', 'refresh')),
  requested_by    text     NOT NULL CHECK (requested_by <> ''),
  requested_at    timestamptz NOT NULL DEFAULT now(),
  state           text     NOT NULL DEFAULT 'queued'
                  CHECK (state IN ('queued', 'queued_next_day', 'running', 'done', 'partial', 'error', 'refused')),
  refused_reason  text     CHECK (refused_reason IN ('daily_limit', 'refresh_limit', 'global_pause')),
  run_id          bigint   REFERENCES jobs.run(id),
  started_at      timestamptz,
  finished_at     timestamptz,
  requests_made   smallint NOT NULL DEFAULT 0 CHECK (requests_made >= 0),
  summary         jsonb    CHECK (jsonb_typeof(summary) = 'object'),
  UNIQUE (id, listing_id),
  -- A refused report has a reason. Other states have none.
  CHECK ((state = 'refused') = (refused_reason IS NOT NULL)),
  -- A favorite is never refused. Over the limit it waits for the next day (design section 8.2).
  CHECK (NOT (trigger = 'favorite' AND state = 'refused')),
  CHECK (finished_at IS NULL OR started_at IS NULL OR finished_at >= started_at)
);
CREATE INDEX listing_report_listing_ix ON core.listing_report (listing_id, requested_at DESC);
CREATE INDEX listing_report_open_ix ON core.listing_report (state, requested_at)
  WHERE state IN ('queued', 'queued_next_day', 'running');
COMMENT ON TABLE core.listing_report IS 'One area report request for a listing (subsystem-area-intel.md 3.4). A button, a new favorite, the Scout AI or a refresh creates it. The worker runs it.';
COMMENT ON COLUMN core.listing_report.id IS 'Report id.';
COMMENT ON COLUMN core.listing_report.listing_id IS 'Listing of the report (core.listing).';
COMMENT ON COLUMN core.listing_report.parts IS 'Requested parts: a subset of parcel, house_permit, activity and plan.';
COMMENT ON COLUMN core.listing_report.radius_m IS 'Search radius in meters, from 100 to 1,609 (1 mile).';
COMMENT ON COLUMN core.listing_report.trigger IS 'What created the request: button, favorite, ai or refresh.';
COMMENT ON COLUMN core.listing_report.requested_by IS 'Actor text of the requester, for example user:1 or ai:2:scout_chat.';
COMMENT ON COLUMN core.listing_report.requested_at IS 'Request time.';
COMMENT ON COLUMN core.listing_report.state IS 'State: queued, queued_next_day, running, done, partial, error or refused.';
COMMENT ON COLUMN core.listing_report.refused_reason IS 'Reason for a refused request: daily_limit, refresh_limit or global_pause. Never for a favorite.';
COMMENT ON COLUMN core.listing_report.run_id IS 'Worker run of the report (jobs.run).';
COMMENT ON COLUMN core.listing_report.started_at IS 'Start time of the run.';
COMMENT ON COLUMN core.listing_report.finished_at IS 'End time of the run.';
COMMENT ON COLUMN core.listing_report.requests_made IS 'Count of outbound requests that the report sent.';
COMMENT ON COLUMN core.listing_report.summary IS 'Counts for each part, kind and distance band, as a JSON object.';

CREATE TABLE core.listing_report_layer (
  report_id    bigint   NOT NULL REFERENCES core.listing_report(id) ON DELETE CASCADE,
  layer_key    text     NOT NULL REFERENCES core.gis_layer(key),
  outcome      text     NOT NULL CHECK (outcome IN ('ok', 'empty', 'error', 'truncated', 'cached', 'off',
                                                    'denied', 'blocked', 'budget')),
  http_status  smallint CHECK (http_status BETWEEN 100 AND 599),
  error_text   text     CHECK (length(error_text) <= 2000),
  item_count   int      NOT NULL DEFAULT 0 CHECK (item_count >= 0),
  duration_ms  int      CHECK (duration_ms >= 0),
  fetched_at   timestamptz,
  PRIMARY KEY (report_id, layer_key)
);
CREATE INDEX listing_report_layer_layer_ix ON core.listing_report_layer (layer_key);
COMMENT ON TABLE core.listing_report_layer IS 'Result of one layer query in one report. The report source list shows it.';
COMMENT ON COLUMN core.listing_report_layer.report_id IS 'Report (core.listing_report).';
COMMENT ON COLUMN core.listing_report_layer.layer_key IS 'Layer (core.gis_layer).';
COMMENT ON COLUMN core.listing_report_layer.outcome IS 'Outcome: ok, empty, error, truncated, cached, off, denied, blocked or budget.';
COMMENT ON COLUMN core.listing_report_layer.http_status IS 'HTTP status of the last request. Null if no request was sent.';
COMMENT ON COLUMN core.listing_report_layer.error_text IS 'Short error text, 2,000 characters or fewer. No secret.';
COMMENT ON COLUMN core.listing_report_layer.item_count IS 'Count of items that the layer gave.';
COMMENT ON COLUMN core.listing_report_layer.duration_ms IS 'Query time in milliseconds.';
COMMENT ON COLUMN core.listing_report_layer.fetched_at IS 'Time of the query, or of the cached result.';

-- Permits, activity items and plans -------------------------------------------------------------------

CREATE TABLE core.permit (
  id            bigint   GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  layer_key     text     NOT NULL REFERENCES core.gis_layer(key),
  external_id   text     NOT NULL CHECK (external_id <> ''),
  kind          text     NOT NULL CHECK (kind IN ('building', 'right_of_way', 'shovels')),
  permit_type   text,
  work_desc     text,
  job_value     numeric(12,2) CHECK (job_value >= 0),
  units         int      CHECK (units >= 0),
  applied_on    date,
  issued_on     date,
  finaled_on    date,
  status        text,
  apn_raw       text,
  apn_norm      text     CHECK (apn_norm ~ '^[A-Z0-9]{1,32}$'),
  address_line  text,
  geom          geography(Geometry, 4326),
  detail        jsonb    NOT NULL DEFAULT '{}' CHECK (jsonb_typeof(detail) = 'object'),
  link_url      text     CHECK (link_url ~ '^https?://\S+$'),
  source_stale  boolean  NOT NULL DEFAULT false,
  UNIQUE (layer_key, external_id)
);
SELECT ops.add_provenance_columns('core.permit');
CREATE INDEX permit_apn_ix  ON core.permit (apn_norm);
CREATE INDEX permit_geom_ix ON core.permit USING gist (geom);
COMMENT ON TABLE core.permit IS 'Building and right-of-way permits from open city layers and Shovels (subsystem-area-intel.md 6.2). No applicant, owner or contact field.';
COMMENT ON COLUMN core.permit.id IS 'Permit row id.';
COMMENT ON COLUMN core.permit.layer_key IS 'Layer that gave the permit (core.gis_layer).';
COMMENT ON COLUMN core.permit.external_id IS 'Permit number of the source.';
COMMENT ON COLUMN core.permit.kind IS 'Permit kind: building, right_of_way or shovels.';
COMMENT ON COLUMN core.permit.permit_type IS 'Permit type text of the source.';
COMMENT ON COLUMN core.permit.work_desc IS 'Work description. Untrusted text from the source. The AI treats it as data.';
COMMENT ON COLUMN core.permit.job_value IS 'Job value in USD.';
COMMENT ON COLUMN core.permit.units IS 'Count of housing units of the permit.';
COMMENT ON COLUMN core.permit.applied_on IS 'Application date.';
COMMENT ON COLUMN core.permit.issued_on IS 'Issue date.';
COMMENT ON COLUMN core.permit.finaled_on IS 'Final inspection date.';
COMMENT ON COLUMN core.permit.status IS 'Permit status text of the source.';
COMMENT ON COLUMN core.permit.apn_raw IS 'Parcel number as the layer gives it.';
COMMENT ON COLUMN core.permit.apn_norm IS 'Normalized parcel number (subsystem-property-context.md 5.3). The link to the house uses it.';
COMMENT ON COLUMN core.permit.address_line IS 'Street address of the permit.';
COMMENT ON COLUMN core.permit.geom IS 'Location or shape of the permit (WGS 84).';
COMMENT ON COLUMN core.permit.detail IS 'Other allowlisted attributes as a JSON object.';
COMMENT ON COLUMN core.permit.link_url IS 'Permit page URL of the source. Shown as a link only.';
COMMENT ON COLUMN core.permit.source_stale IS 'Copy of the layer state at fetch time. True if the layer was stale.';

CREATE TABLE core.activity_item (
  id             bigint   GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  layer_key      text     NOT NULL REFERENCES core.gis_layer(key),
  external_id    text     NOT NULL CHECK (external_id <> ''),
  group_id       text,
  kind           text     NOT NULL CHECK (kind IN ('road_project', 'closure', 'roadwork_event', 'development')),
  title          text     NOT NULL,
  description    text,
  status         text,
  agency         text,
  starts_on      date,
  ends_on        date,
  hearing_on     date,
  full_closure   boolean,
  housing_units  int      CHECK (housing_units >= 0),
  value_usd      numeric(14,2) CHECK (value_usd >= 0),
  geom           geography(Geometry, 4326) NOT NULL,
  detail         jsonb    NOT NULL DEFAULT '{}' CHECK (jsonb_typeof(detail) = 'object'),
  link_url       text     CHECK (link_url ~ '^https?://\S+$'),
  source_stale   boolean  NOT NULL DEFAULT false,
  UNIQUE (layer_key, external_id)
);
SELECT ops.add_provenance_columns('core.activity_item');
CREATE INDEX activity_item_geom_ix ON core.activity_item USING gist (geom);
COMMENT ON TABLE core.activity_item IS 'Activity near listings: road projects, closures, road work events and development applications (subsystem-area-intel.md 6.2).';
COMMENT ON COLUMN core.activity_item.id IS 'Activity item id.';
COMMENT ON COLUMN core.activity_item.layer_key IS 'Layer that gave the item (core.gis_layer).';
COMMENT ON COLUMN core.activity_item.external_id IS 'Id of the source: pin, RecordID, PROJ_NO or event id.';
COMMENT ON COLUMN core.activity_item.group_id IS 'Parent id that groups child records: UDOT pin or Boise ParentRecordID.';
COMMENT ON COLUMN core.activity_item.kind IS 'Item kind: road_project, closure, roadwork_event or development.';
COMMENT ON COLUMN core.activity_item.title IS 'Title. Untrusted text from the source.';
COMMENT ON COLUMN core.activity_item.description IS 'Description. Untrusted text from the source. The AI treats it as data.';
COMMENT ON COLUMN core.activity_item.status IS 'Status text of the source.';
COMMENT ON COLUMN core.activity_item.agency IS 'Agency, for example UDOT, ACHD, Lehi City or COMPASS.';
COMMENT ON COLUMN core.activity_item.starts_on IS 'Start date.';
COMMENT ON COLUMN core.activity_item.ends_on IS 'End date.';
COMMENT ON COLUMN core.activity_item.hearing_on IS 'Public hearing date of a development application.';
COMMENT ON COLUMN core.activity_item.full_closure IS 'True for a full road closure.';
COMMENT ON COLUMN core.activity_item.housing_units IS 'Count of housing units of a development application.';
COMMENT ON COLUMN core.activity_item.value_usd IS 'Project value in USD.';
COMMENT ON COLUMN core.activity_item.geom IS 'Location or shape of the item (WGS 84).';
COMMENT ON COLUMN core.activity_item.detail IS 'Other allowlisted attributes as a JSON object.';
COMMENT ON COLUMN core.activity_item.link_url IS 'Item page URL of the source. Shown as a link only.';
COMMENT ON COLUMN core.activity_item.source_stale IS 'Copy of the layer state at fetch time. True if the layer was stale.';

CREATE TABLE core.plan_item (
  id            bigint   GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  layer_key     text     NOT NULL REFERENCES core.gis_layer(key),
  external_id   text     NOT NULL CHECK (external_id <> ''),
  kind          text     NOT NULL CHECK (kind IN ('rtp_project', 'tip_project', 'cip_project', 'five_year_plan',
                                                    'future_land_use', 'general_plan_area')),
  plan_name     text     NOT NULL,
  title         text     NOT NULL,
  description   text,
  phase         text,
  start_year    smallint CHECK (start_year BETWEEN 1990 AND 2100),
  cost_usd      numeric(14,2) CHECK (cost_usd >= 0),
  land_use      text,
  max_du_acre   numeric(6,2) CHECK (max_du_acre >= 0),
  plan_url      text     CHECK (plan_url ~ '^https?://\S+$'),
  geom          geography(Geometry, 4326) NOT NULL,
  detail        jsonb    NOT NULL DEFAULT '{}' CHECK (jsonb_typeof(detail) = 'object'),
  source_stale  boolean  NOT NULL DEFAULT false,
  UNIQUE (layer_key, external_id)
);
SELECT ops.add_provenance_columns('core.plan_item');
CREATE INDEX plan_item_geom_ix ON core.plan_item USING gist (geom);
COMMENT ON TABLE core.plan_item IS 'City and regional plan items near listings: transport plans, capital projects and future land use (subsystem-area-intel.md 6.2).';
COMMENT ON COLUMN core.plan_item.id IS 'Plan item id.';
COMMENT ON COLUMN core.plan_item.layer_key IS 'Layer that gave the item (core.gis_layer).';
COMMENT ON COLUMN core.plan_item.external_id IS 'Id of the source.';
COMMENT ON COLUMN core.plan_item.kind IS 'Item kind: rtp_project, tip_project, cip_project, five_year_plan, future_land_use or general_plan_area.';
COMMENT ON COLUMN core.plan_item.plan_name IS 'Plan name, for example WFRC RTP 2023-2050 or ACHD IFYWP 2026-2030.';
COMMENT ON COLUMN core.plan_item.title IS 'Title. Untrusted text from the source.';
COMMENT ON COLUMN core.plan_item.description IS 'Description. Untrusted text from the source. The AI treats it as data.';
COMMENT ON COLUMN core.plan_item.phase IS 'Plan phase text of the source.';
COMMENT ON COLUMN core.plan_item.start_year IS 'Construction or forecast start year. After 2031 the report shows the item in the long-range group.';
COMMENT ON COLUMN core.plan_item.cost_usd IS 'Cost in USD.';
COMMENT ON COLUMN core.plan_item.land_use IS 'Future land-use class.';
COMMENT ON COLUMN core.plan_item.max_du_acre IS 'Maximum dwelling units for each acre (WFRC MaxDUA).';
COMMENT ON COLUMN core.plan_item.plan_url IS 'Plan page URL: PlanSource, Link, fact sheet or the city plan page. Shown as a link only.';
COMMENT ON COLUMN core.plan_item.geom IS 'Location or shape of the item (WGS 84).';
COMMENT ON COLUMN core.plan_item.detail IS 'Other allowlisted attributes as a JSON object.';
COMMENT ON COLUMN core.plan_item.source_stale IS 'Copy of the layer state at fetch time. True if the layer was stale.';

-- The link from a listing to each item. Exactly one item column is set.
CREATE TABLE core.listing_item_link (
  id                bigint  GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  listing_id        bigint  NOT NULL REFERENCES core.listing(id) ON DELETE CASCADE,
  report_id         bigint  NOT NULL,
  permit_id         bigint  REFERENCES core.permit(id) ON DELETE CASCADE,
  activity_item_id  bigint  REFERENCES core.activity_item(id) ON DELETE CASCADE,
  plan_item_id      bigint  REFERENCES core.plan_item(id) ON DELETE CASCADE,
  relation          text    NOT NULL CHECK (relation IN ('on_parcel', 'contains_listing', 'nearby')),
  distance_m        real    NOT NULL CHECK (distance_m >= 0),
  band_mi           numeric(3,2) NOT NULL CHECK (band_mi IN (0.25, 0.50, 1.00)),
  -- The report must belong to the same listing.
  FOREIGN KEY (report_id, listing_id) REFERENCES core.listing_report(id, listing_id) ON DELETE CASCADE,
  CHECK (num_nonnulls(permit_id, activity_item_id, plan_item_id) = 1),
  UNIQUE NULLS NOT DISTINCT (report_id, permit_id, activity_item_id, plan_item_id)
);
CREATE INDEX listing_item_link_listing_ix  ON core.listing_item_link (listing_id, report_id);
CREATE INDEX listing_item_link_permit_ix   ON core.listing_item_link (permit_id) WHERE permit_id IS NOT NULL;
CREATE INDEX listing_item_link_activity_ix ON core.listing_item_link (activity_item_id) WHERE activity_item_id IS NOT NULL;
CREATE INDEX listing_item_link_plan_ix     ON core.listing_item_link (plan_item_id) WHERE plan_item_id IS NOT NULL;
COMMENT ON TABLE core.listing_item_link IS 'Link from a listing and a report to one permit, activity item or plan item, with the distance band.';
COMMENT ON COLUMN core.listing_item_link.id IS 'Link id.';
COMMENT ON COLUMN core.listing_item_link.listing_id IS 'Listing (core.listing).';
COMMENT ON COLUMN core.listing_item_link.report_id IS 'Report that found the item (core.listing_report of the same listing).';
COMMENT ON COLUMN core.listing_item_link.permit_id IS 'Permit (core.permit). Exactly one of the three item columns is set.';
COMMENT ON COLUMN core.listing_item_link.activity_item_id IS 'Activity item (core.activity_item). Exactly one of the three item columns is set.';
COMMENT ON COLUMN core.listing_item_link.plan_item_id IS 'Plan item (core.plan_item). Exactly one of the three item columns is set.';
COMMENT ON COLUMN core.listing_item_link.relation IS 'Relation: on_parcel, contains_listing or nearby.';
COMMENT ON COLUMN core.listing_item_link.distance_m IS 'Straight-line distance from the listing in meters. 0 if the item touches the listing point.';
COMMENT ON COLUMN core.listing_item_link.band_mi IS 'Distance band in miles: 0.25, 0.50 or 1.00.';

-- Parcels ---------------------------------------------------------------------------------------------

ALTER TABLE core.parcel
  ADD COLUMN geom               geography(MultiPolygon, 4326),
  ADD COLUMN acres              numeric(10,4) CHECK (acres >= 0),
  ADD COLUMN land_use_code      text,
  ADD COLUMN housing_units      real CHECK (housing_units >= 0),
  ADD COLUMN subdivision        text,
  ADD COLUMN lot                text,
  ADD COLUMN block              text,
  ADD COLUMN legal_desc         text,
  ADD COLUMN zoning_class       text,
  ADD COLUMN zoning_code_url    text CHECK (zoning_code_url ~ '^https?://\S+$'),
  ADD COLUMN future_land_use    text,
  ADD COLUMN last_vesting_entry text,
  ADD COLUMN match_distance_m   real CHECK (match_distance_m >= 0),
  ADD COLUMN layer_key          text REFERENCES core.gis_layer(key);
CREATE INDEX parcel_geom_gix ON core.parcel USING gist (geom);
COMMENT ON COLUMN core.parcel.geom IS 'Parcel polygon (WGS 84). The map draws it for the open listing.';
COMMENT ON COLUMN core.parcel.acres IS 'Parcel area in acres from the layer.';
COMMENT ON COLUMN core.parcel.land_use_code IS 'Land-use code: SLCo property_type, LIR PROP_CLASS or Ada PROPCODE.';
COMMENT ON COLUMN core.parcel.housing_units IS 'Count of housing units from the layer.';
COMMENT ON COLUMN core.parcel.subdivision IS 'Subdivision name.';
COMMENT ON COLUMN core.parcel.lot IS 'Lot text, for example "1 & 44".';
COMMENT ON COLUMN core.parcel.block IS 'Block text.';
COMMENT ON COLUMN core.parcel.legal_desc IS 'Legal description of the layer.';
COMMENT ON COLUMN core.parcel.zoning_class IS 'Zoning class name.';
COMMENT ON COLUMN core.parcel.zoning_code_url IS 'URL of the zoning code text. Shown as a link only.';
COMMENT ON COLUMN core.parcel.future_land_use IS 'Future land-use class of the general plan.';
COMMENT ON COLUMN core.parcel.last_vesting_entry IS 'Last vesting document entry: SLCo last_vesting or Lehi VESTING_DOC.';
COMMENT ON COLUMN core.parcel.match_distance_m IS 'Distance from the listing point to the parcel in meters. 0 if the parcel contains the point.';
COMMENT ON COLUMN core.parcel.layer_key IS 'Layer that gave the parcel geometry and lot fields (core.gis_layer).';

CREATE TABLE core.parcel_district (
  parcel_id  bigint NOT NULL REFERENCES core.parcel(id) ON DELETE CASCADE,
  layer_key  text   NOT NULL REFERENCES core.gis_layer(key),
  name       text   NOT NULL CHECK (name <> ''),
  kind       text   NOT NULL CHECK (kind <> ''),
  rate_info  numeric(10,6),
  PRIMARY KEY (parcel_id, layer_key, name)
);
COMMENT ON TABLE core.parcel_district IS 'Taxing and service districts of a parcel: school, fire, sewer and water, tax entities and CRA areas.';
COMMENT ON COLUMN core.parcel_district.parcel_id IS 'Parcel (core.parcel).';
COMMENT ON COLUMN core.parcel_district.layer_key IS 'Layer that gave the district (core.gis_layer).';
COMMENT ON COLUMN core.parcel_district.name IS 'District name.';
COMMENT ON COLUMN core.parcel_district.kind IS 'District kind, for example school, fire, sewer_water, tax_entity or cra.';
COMMENT ON COLUMN core.parcel_district.rate_info IS 'Rate of the district for information only. Code never sums these values.';

CREATE TABLE core.parcel_document (
  parcel_id    bigint NOT NULL REFERENCES core.parcel(id) ON DELETE CASCADE,
  doc_ref      text   NOT NULL CHECK (doc_ref <> ''),
  ref_kind     text   NOT NULL CHECK (ref_kind IN ('book_page', 'entry', 'instrument')),
  doc_type     text,
  recorded_on  date,
  link_url     text   CHECK (link_url ~ '^https?://\S+$'),
  layer_key    text   NOT NULL REFERENCES core.gis_layer(key),
  PRIMARY KEY (parcel_id, doc_ref)
);
COMMENT ON TABLE core.parcel_document IS 'Recorded document numbers of a parcel: plat, vesting and legal references.';
COMMENT ON COLUMN core.parcel_document.parcel_id IS 'Parcel (core.parcel).';
COMMENT ON COLUMN core.parcel_document.doc_ref IS 'Document reference, for example 3827-0033, 35321-2014 or an Ada instrument number.';
COMMENT ON COLUMN core.parcel_document.ref_kind IS 'Reference kind: book_page, entry or instrument.';
COMMENT ON COLUMN core.parcel_document.doc_type IS 'Document type, for example plat, vesting or legal.';
COMMENT ON COLUMN core.parcel_document.recorded_on IS 'Recording date.';
COMMENT ON COLUMN core.parcel_document.link_url IS 'County search or image page. The server never fetches it.';
COMMENT ON COLUMN core.parcel_document.layer_key IS 'Layer that gave the reference (core.gis_layer).';

-- Residential parcel points for the cluster rule (design section 6.5). AI-9 loads them each year.
CREATE TABLE core.parcel_point (
  county_fips  text     NOT NULL CHECK (county_fips IN ('49035', '49049', '16001')),
  apn_norm     text     NOT NULL CHECK (apn_norm ~ '^[A-Z0-9]{1,32}$'),
  is_res       boolean  NOT NULL,
  units        real     NOT NULL DEFAULT 0 CHECK (units >= 0),
  land_use     text,
  geom_m       geometry(Point, 5070) NOT NULL,
  as_of        date     NOT NULL,
  source_id    smallint NOT NULL REFERENCES core.source(id),
  last_run_id  bigint   REFERENCES jobs.run(id),
  PRIMARY KEY (county_fips, apn_norm)
);
CREATE INDEX parcel_point_res_gix ON core.parcel_point USING gist (geom_m) WHERE is_res;
COMMENT ON TABLE core.parcel_point IS 'One point for each parcel with its housing units, for the residential test of the cluster rule. No polygon. No owner field.';
COMMENT ON COLUMN core.parcel_point.county_fips IS 'County FIPS code: 49035 (Salt Lake), 49049 (Utah County, Lehi) or 16001 (Ada).';
COMMENT ON COLUMN core.parcel_point.apn_norm IS 'Normalized parcel number.';
COMMENT ON COLUMN core.parcel_point.is_res IS 'True if the parcel has one or more housing units (design section 6.5 gives the rule for each county).';
COMMENT ON COLUMN core.parcel_point.units IS 'Count of housing units. An estimate for Ada (count of resichar rows).';
COMMENT ON COLUMN core.parcel_point.land_use IS 'Land-use text of the source.';
COMMENT ON COLUMN core.parcel_point.geom_m IS 'Point on the parcel surface in meters (EPSG 5070, equal-area projection).';
COMMENT ON COLUMN core.parcel_point.as_of IS 'Date of the source data.';
COMMENT ON COLUMN core.parcel_point.source_id IS 'Source of the point (core.source).';
COMMENT ON COLUMN core.parcel_point.last_run_id IS 'Last load run that wrote the point (jobs.run).';

-- Cluster rules and stored clusters (design section 6.7) ---------------------------------------------

CREATE TABLE core.cluster_rule (
  id               int     GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  name             text    NOT NULL CHECK (name <> '' AND length(name) <= 80),
  intent           text    NOT NULL CHECK (intent IN ('live_near', 'avoid')),
  color            text    NOT NULL CHECK (color ~ '^#[0-9A-Fa-f]{6}$'),
  categories       text[]  NOT NULL CHECK (cardinality(categories) > 0),
  min_count        int     NOT NULL CHECK (min_count BETWEEN 2 AND 10),
  eps_m            real    CHECK (eps_m BETWEEN 50 AND 400),
  res_mode         text    NOT NULL DEFAULT 'count' CHECK (res_mode IN ('off', 'count', 'density')),
  res_dist_m       real    CHECK (res_dist_m > 0 AND res_dist_m <= 1000),
  min_res_units    real    NOT NULL DEFAULT 1 CHECK (min_res_units >= 0),
  min_units_acre   real    NOT NULL DEFAULT 3 CHECK (min_units_acre >= 0),
  include_unknown  boolean NOT NULL DEFAULT false,
  exclude_chains   boolean NOT NULL DEFAULT false,
  region           text    CHECK (region IN ('utah', 'boise')),
  created_by       text    NOT NULL,
  created_at       timestamptz NOT NULL DEFAULT now(),
  updated_at       timestamptz NOT NULL DEFAULT now()
);
COMMENT ON TABLE core.cluster_rule IS 'Saved amenity cluster rules, for example the presets "Your rule" and "Suggested" (subsystem-area-intel.md 6.7 and 7).';
COMMENT ON COLUMN core.cluster_rule.id IS 'Rule id.';
COMMENT ON COLUMN core.cluster_rule.name IS 'Rule name, 80 characters or fewer.';
COMMENT ON COLUMN core.cluster_rule.intent IS 'Intent: live_near or avoid.';
COMMENT ON COLUMN core.cluster_rule.color IS 'Map color as #RRGGBB.';
COMMENT ON COLUMN core.cluster_rule.categories IS 'Place categories (core.place_category keys) that count for the rule.';
COMMENT ON COLUMN core.cluster_rule.min_count IS 'Minimum count of places in a cluster, from 2 to 10.';
COMMENT ON COLUMN core.cluster_rule.eps_m IS 'Cluster distance in meters, from 50 to 400. Null: the block_m of each rule area.';
COMMENT ON COLUMN core.cluster_rule.res_mode IS 'Residential test: off, count or density.';
COMMENT ON COLUMN core.cluster_rule.res_dist_m IS 'Distance for the residential test in meters. Null: the same as the cluster distance.';
COMMENT ON COLUMN core.cluster_rule.min_res_units IS 'Mode count: minimum housing units within res_dist_m of the cluster.';
COMMENT ON COLUMN core.cluster_rule.min_units_acre IS 'Mode density: minimum housing units for each acre. Not calibrated (design section 7.4).';
COMMENT ON COLUMN core.cluster_rule.include_unknown IS 'True if places with status unknown count.';
COMMENT ON COLUMN core.cluster_rule.exclude_chains IS 'True if places with a brand do not count.';
COMMENT ON COLUMN core.cluster_rule.region IS 'Region: utah or boise. Null: both.';
COMMENT ON COLUMN core.cluster_rule.created_by IS 'Actor text of the creator.';
COMMENT ON COLUMN core.cluster_rule.created_at IS 'Time when the rule was created.';
COMMENT ON COLUMN core.cluster_rule.updated_at IS 'Time of the last change.';

-- cluster_no starts at 0 in each partition (ST_ClusterDBSCAN), so part_key is part of the key.
CREATE TABLE core.amenity_cluster (
  rule_id         int    NOT NULL REFERENCES core.cluster_rule(id) ON DELETE CASCADE,
  part_key        text   NOT NULL CHECK (part_key ~ '^(a[0-9]+|utah|boise)$'),
  cluster_no      int    NOT NULL CHECK (cluster_no >= 0),
  computed_at     timestamptz NOT NULL,
  n_places        int    NOT NULL CHECK (n_places >= 2),
  counts          jsonb  NOT NULL CHECK (jsonb_typeof(counts) = 'object'),
  res_units       real   NOT NULL CHECK (res_units >= 0),
  units_per_acre  real   CHECK (units_per_acre >= 0),
  geom_m          geometry(Geometry, 5070) NOT NULL,
  geom            geography(Geometry, 4326) NOT NULL,
  PRIMARY KEY (rule_id, part_key, cluster_no)
);
CREATE INDEX amenity_cluster_gix ON core.amenity_cluster USING gist (geom_m);
COMMENT ON TABLE core.amenity_cluster IS 'Stored clusters of a saved rule. The recompute job writes them after each places load. Derived data.';
COMMENT ON COLUMN core.amenity_cluster.rule_id IS 'Rule (core.cluster_rule).';
COMMENT ON COLUMN core.amenity_cluster.part_key IS 'Partition of the cluster function: a<area id> for a rule area, or the region utah or boise.';
COMMENT ON COLUMN core.amenity_cluster.cluster_no IS 'Cluster number in the partition. It starts at 0 in each partition.';
COMMENT ON COLUMN core.amenity_cluster.computed_at IS 'Calculation time.';
COMMENT ON COLUMN core.amenity_cluster.n_places IS 'Count of places in the cluster.';
COMMENT ON COLUMN core.amenity_cluster.counts IS 'Count of places for each rule group as JSON, for example {"restaurant":5,"coffee":2}.';
COMMENT ON COLUMN core.amenity_cluster.res_units IS 'Housing units within the residential distance of the cluster.';
COMMENT ON COLUMN core.amenity_cluster.units_per_acre IS 'Housing units for each acre of the cluster buffer. Null if not calculated.';
COMMENT ON COLUMN core.amenity_cluster.geom_m IS 'Cluster shape in meters (EPSG 5070).';
COMMENT ON COLUMN core.amenity_cluster.geom IS 'Cluster shape (WGS 84) for the map.';

CREATE TABLE core.amenity_cluster_place (
  rule_id     int    NOT NULL,
  part_key    text   NOT NULL,
  cluster_no  int    NOT NULL,
  place_id    bigint NOT NULL REFERENCES core.place(id) ON DELETE CASCADE,
  PRIMARY KEY (rule_id, part_key, cluster_no, place_id),
  FOREIGN KEY (rule_id, part_key, cluster_no)
    REFERENCES core.amenity_cluster(rule_id, part_key, cluster_no) ON DELETE CASCADE
);
CREATE INDEX amenity_cluster_place_place_ix ON core.amenity_cluster_place (place_id);
COMMENT ON TABLE core.amenity_cluster_place IS 'Places of each stored cluster.';
COMMENT ON COLUMN core.amenity_cluster_place.rule_id IS 'Rule of the cluster.';
COMMENT ON COLUMN core.amenity_cluster_place.part_key IS 'Partition of the cluster.';
COMMENT ON COLUMN core.amenity_cluster_place.cluster_no IS 'Cluster number in the partition.';
COMMENT ON COLUMN core.amenity_cluster_place.place_id IS 'Place in the cluster (core.place).';

-- raw.record: add the entity types of the area report (design section 2) ----------------------------
-- The block keeps each value that the current constraint allows, so a change by another package stays.
DO $do$
DECLARE
  def  text;
  vals text[];
BEGIN
  SELECT pg_get_constraintdef(oid) INTO def
    FROM pg_constraint
   WHERE conrelid = 'raw.record'::regclass AND conname = 'record_entity_type_check';
  IF def IS NULL THEN
    RAISE EXCEPTION 'AI-1: the constraint raw.record.record_entity_type_check does not exist.';
  END IF;
  -- PostgreSQL prints the list as ARRAY['listing'::text, ...] or as '{listing,...}'::text[].
  -- Both forms give the same lowercase words after ANY. The type name text is not a value.
  SELECT array_agg(m.v[1] ORDER BY m.n) INTO vals
    FROM regexp_matches(substring(def FROM position('ANY' IN def)), '([a-z_]+)', 'g') WITH ORDINALITY AS m(v, n)
   WHERE m.v[1] <> 'text';
  IF vals IS NULL OR NOT vals @> ARRAY['listing', 'place', 'submission'] THEN
    RAISE EXCEPTION 'AI-1: the value list of record_entity_type_check is not readable: %', def;
  END IF;
  vals := vals || ARRAY(SELECT e FROM unnest(ARRAY['parcel', 'permit', 'activity_item', 'plan_item']) e
                         WHERE e <> ALL (vals));
  ALTER TABLE raw.record DROP CONSTRAINT record_entity_type_check;
  EXECUTE format('ALTER TABLE raw.record ADD CONSTRAINT record_entity_type_check CHECK (entity_type = ANY (%L::text[]))',
                 vals);
END
$do$;

-- Grants ------------------------------------------------------------------------------------------------

-- Seed and catalog tables: the worker loaders and the explorer write them. The app reads them.
GRANT SELECT ON core.gis_layer, core.city_link TO scout_app;
GRANT SELECT, INSERT, UPDATE ON core.gis_layer, core.city_link TO scout_worker, scout_explorer;

-- Report requests: the app creates a request (button or favorite). The worker runs it.
GRANT SELECT, INSERT, UPDATE ON core.listing_report TO scout_app, scout_explorer;
GRANT SELECT, INSERT, UPDATE, DELETE ON core.listing_report TO scout_worker;
GRANT SELECT ON core.listing_report_layer TO scout_app;
GRANT SELECT, INSERT, UPDATE ON core.listing_report_layer TO scout_explorer;
GRANT SELECT, INSERT, UPDATE, DELETE ON core.listing_report_layer TO scout_worker;

-- Items, parcel details, parcel points and stored clusters: only the worker writes them.
GRANT SELECT ON core.permit, core.activity_item, core.plan_item, core.listing_item_link,
                core.parcel_district, core.parcel_document, core.parcel_point,
                core.amenity_cluster, core.amenity_cluster_place
  TO scout_app;
GRANT SELECT, INSERT, UPDATE ON core.permit, core.activity_item, core.plan_item, core.listing_item_link,
                                core.parcel_district, core.parcel_document, core.parcel_point,
                                core.amenity_cluster, core.amenity_cluster_place
  TO scout_explorer;
GRANT SELECT, INSERT, UPDATE, DELETE ON core.permit, core.activity_item, core.plan_item, core.listing_item_link,
                                        core.parcel_district, core.parcel_document, core.parcel_point,
                                        core.amenity_cluster, core.amenity_cluster_place
  TO scout_worker;

-- Cluster rules: a person edits them in the app (owner decision: rule edits in the UI only).
GRANT SELECT, INSERT, UPDATE, DELETE ON core.cluster_rule TO scout_app;
GRANT SELECT, INSERT, UPDATE ON core.cluster_rule TO scout_explorer;
GRANT SELECT ON core.cluster_rule TO scout_worker;

-- query_data reads each table of this file (scout/db/readonly-tables.txt).
GRANT SELECT ON core.gis_layer, core.city_link, core.listing_report, core.listing_report_layer,
                core.permit, core.activity_item, core.plan_item, core.listing_item_link,
                core.parcel_district, core.parcel_document, core.parcel_point,
                core.cluster_rule, core.amenity_cluster, core.amenity_cluster_place
  TO scout_readonly;

RESET ROLE;

-- migrate:down
SET LOCAL ROLE scout_owner;
DROP TABLE core.amenity_cluster_place, core.amenity_cluster, core.cluster_rule, core.parcel_point,
           core.parcel_document, core.parcel_district, core.listing_item_link, core.plan_item,
           core.activity_item, core.permit, core.listing_report_layer, core.listing_report, core.city_link;
ALTER TABLE core.parcel
  DROP COLUMN geom, DROP COLUMN acres, DROP COLUMN land_use_code, DROP COLUMN housing_units,
  DROP COLUMN subdivision, DROP COLUMN lot, DROP COLUMN block, DROP COLUMN legal_desc,
  DROP COLUMN zoning_class, DROP COLUMN zoning_code_url, DROP COLUMN future_land_use,
  DROP COLUMN last_vesting_entry, DROP COLUMN match_distance_m, DROP COLUMN layer_key;
DROP TABLE core.gis_layer;
-- Remove the four entity types again. NOT VALID keeps old rows with these types.
DO $do$
DECLARE
  def  text;
  vals text[];
BEGIN
  SELECT pg_get_constraintdef(oid) INTO def
    FROM pg_constraint
   WHERE conrelid = 'raw.record'::regclass AND conname = 'record_entity_type_check';
  SELECT array_agg(m.v[1] ORDER BY m.n) INTO vals
    FROM regexp_matches(substring(def FROM position('ANY' IN def)), '([a-z_]+)', 'g') WITH ORDINALITY AS m(v, n)
   WHERE m.v[1] <> 'text' AND m.v[1] <> ALL (ARRAY['parcel', 'permit', 'activity_item', 'plan_item']);
  IF vals IS NULL OR NOT vals @> ARRAY['listing', 'place', 'submission'] THEN
    RAISE EXCEPTION 'AI-1: the value list of record_entity_type_check is not readable: %', def;
  END IF;
  ALTER TABLE raw.record DROP CONSTRAINT record_entity_type_check;
  EXECUTE format('ALTER TABLE raw.record ADD CONSTRAINT record_entity_type_check CHECK (entity_type = ANY (%L::text[])) NOT VALID',
                 vals);
END
$do$;
RESET ROLE;
