-- migrate:up
-- Work package AI-2. Layer catalog support (subsystem-area-intel.md sections 5, 6.1, 8.1 and row AI-2).
--
-- This file creates no table. It does these steps:
-- 1. It adds the catalog columns of AI-2 to core.gis_layer: design_ref, geometry_type, planned_state,
--    fallback_for, source_slug, fields_checked_at and fields_check_note.
-- 2. It makes "off" the default state of a new layer. A layer can become active or stale only after
--    one metadata request confirmed each out_fields entry (constraint gis_layer_checked_before_use).
--    scout/scout/records/gis_layer_check.py sends that request through scout.egress.
-- 3. A trigger sets the layer off again when its URL or its field lists change.
-- 4. It adds the jobs.provider rows of the area report hosts that PC-4 does not add
--    (subsystem-area-intel.md section 8.1). Each provider stays off after install.
--    PC-4 (0360_pc_4_parcel_providers.sql) adds slco-gis, slc-gis, arcgis-services1 and arcgis-services2.
-- The layer rows and the core.source rows are in the seed scout/db/seeds/gis_layers.sql.
SET LOCAL ROLE scout_owner;

-- 1. Catalog columns ----------------------------------------------------------------------------------

ALTER TABLE core.gis_layer
  ADD COLUMN design_ref        text CHECK (design_ref ~ '^[PA][0-9]{1,2}$'),
  ADD COLUMN geometry_type     text CHECK (geometry_type IN ('point', 'line', 'polygon')),
  ADD COLUMN planned_state     text NOT NULL DEFAULT 'active' CHECK (planned_state IN ('active', 'stale', 'off')),
  ADD COLUMN fallback_for      text REFERENCES core.gis_layer(key),
  ADD COLUMN source_slug       text REFERENCES core.source(slug),
  ADD COLUMN fields_checked_at timestamptz,
  ADD COLUMN fields_check_note text CHECK (length(fields_check_note) <= 2000),
  ADD CONSTRAINT gis_layer_fallback_not_self CHECK (fallback_for <> key);
CREATE INDEX gis_layer_fallback_ix ON core.gis_layer (fallback_for) WHERE fallback_for IS NOT NULL;
COMMENT ON COLUMN core.gis_layer.design_ref IS 'Row of subsystem-area-intel.md section 5, for example P1 or A17.';
COMMENT ON COLUMN core.gis_layer.geometry_type IS 'Geometry of the layer: point, line or polygon. The metadata check confirms it. Line and polygon layers in a radius query send maxAllowableOffset.';
COMMENT ON COLUMN core.gis_layer.planned_state IS 'State that the layer gets after a passed metadata check: active, stale or off. The seed sets it.';
COMMENT ON COLUMN core.gis_layer.fallback_for IS 'Layer that this layer replaces when that layer gives no result, for example ugrc_lir_utah for lehi_parcels. The report queries a fallback layer only then.';
COMMENT ON COLUMN core.gis_layer.source_slug IS 'Data source of the layer (core.source). It gives the licence note and the attribution text.';
COMMENT ON COLUMN core.gis_layer.fields_checked_at IS 'Time of the last metadata request that confirmed each out_fields entry. Null means not confirmed.';
COMMENT ON COLUMN core.gis_layer.fields_check_note IS 'Result of the last metadata check, for example the missing fields. 2,000 characters or fewer.';

-- 2. No active layer without a confirmed field list ---------------------------------------------------

ALTER TABLE core.gis_layer ALTER COLUMN state SET DEFAULT 'off';
COMMENT ON COLUMN core.gis_layer.state IS 'Layer state: active, stale (the source is not current) or off (the report does not query it). A new layer is off until the metadata check confirms its fields.';
UPDATE core.gis_layer
   SET state = 'off', fields_check_note = 'Waiting for the metadata check.'
 WHERE fields_checked_at IS NULL AND state <> 'off';
ALTER TABLE core.gis_layer
  ADD CONSTRAINT gis_layer_checked_before_use CHECK (state = 'off' OR fields_checked_at IS NOT NULL);

-- 3. A change of the URL or of a field list needs a new check ----------------------------------------

CREATE FUNCTION core.gis_layer_reset_check() RETURNS trigger
LANGUAGE plpgsql SET search_path = pg_catalog, public AS $fn$
BEGIN
  IF (NEW.url, NEW.out_fields, NEW.strip_fields, NEW.field_map, NEW.group_field)
       IS DISTINCT FROM (OLD.url, OLD.out_fields, OLD.strip_fields, OLD.field_map, OLD.group_field)
     AND NEW.fields_checked_at IS NOT DISTINCT FROM OLD.fields_checked_at THEN
    NEW.fields_checked_at := NULL;
    NEW.state := 'off';
    NEW.fields_check_note := 'The URL or a field list changed. Run the metadata check again.';
  END IF;
  RETURN NEW;
END
$fn$;
COMMENT ON FUNCTION core.gis_layer_reset_check() IS
  'Sets a layer off and clears fields_checked_at when its URL or a field list changes without a new metadata check (AI-2).';
REVOKE ALL ON FUNCTION core.gis_layer_reset_check() FROM PUBLIC;
CREATE TRIGGER gis_layer_reset_check BEFORE UPDATE ON core.gis_layer
  FOR EACH ROW EXECUTE FUNCTION core.gis_layer_reset_check();

-- 4. Provider rows of the area report hosts (subsystem-area-intel.md section 8.1) ---------------------

INSERT INTO jobs.provider (key, name, egress_class, hosts, path_prefixes, min_gap_ms, daily_request_budget)
VALUES
  ('arcgis-services', 'ArcGIS Online services (UDOT projects)', 'open_data',
   ARRAY['services.arcgis.com'], ARRAY['/pA2nEVnB6tquxgOW/'], 2000, 100),
  ('arcgis-services5', 'ArcGIS Online services5 (Lehi City)', 'open_data',
   ARRAY['services5.arcgis.com'], ARRAY['/rObWD7PYeLl9jJPT/'], 2000, 100),
  ('arcgis-services9', 'ArcGIS Online services9 (Millcreek)', 'open_data',
   ARRAY['services9.arcgis.com'], ARRAY['/XRrSFvEwSsReIxuA/'], 2000, 50),
  ('southjordan-gis', 'South Jordan GIS (capital projects)', 'open_data',
   ARRAY['gis2.southjordanutah.gov'], ARRAY['/server/rest/services/Planning/'], 2000, 50),
  ('achd-gis', 'ACHD GIS (RITA road work, Five-Year Work Plan)', 'open_data',
   ARRAY['gis.achdidaho.org'], ARRAY['/server/rest/services/RITA/', '/server/rest/services/ArcGIS_Hub/'], 2000, 100),
  ('itd-gis', 'ITD GIS (ITIP capital projects)', 'open_data',
   ARRAY['gisp.itd.idaho.gov'], ARRAY['/server/rest/services/GDWarehouse/'], 2000, 50),
  ('compass-gis', 'COMPASS GIS (entitlements, TIP)', 'open_data',
   ARRAY['swidrdc.org'], ARRAY['/arcgis/rest/services/COMPASSData/'], 2000, 50)
ON CONFLICT (key) DO NOTHING;

RESET ROLE;

-- migrate:down
SET LOCAL ROLE scout_owner;
DELETE FROM jobs.provider p
 WHERE p.key IN ('arcgis-services', 'arcgis-services5', 'arcgis-services9', 'southjordan-gis', 'achd-gis',
                 'itd-gis', 'compass-gis')
   AND NOT EXISTS (SELECT 1 FROM jobs.request_log l WHERE l.provider_key = p.key)
   AND NOT EXISTS (SELECT 1 FROM core.source s WHERE s.provider_key = p.key)
   AND NOT EXISTS (SELECT 1 FROM core.gis_layer g WHERE g.provider_key = p.key);
DROP TRIGGER gis_layer_reset_check ON core.gis_layer;
DROP FUNCTION core.gis_layer_reset_check();
ALTER TABLE core.gis_layer DROP CONSTRAINT gis_layer_checked_before_use;
ALTER TABLE core.gis_layer ALTER COLUMN state SET DEFAULT 'active';
COMMENT ON COLUMN core.gis_layer.state IS 'Layer state: active, stale (the source is not current) or off (the report does not query it).';
ALTER TABLE core.gis_layer
  DROP CONSTRAINT gis_layer_fallback_not_self,
  DROP COLUMN fields_check_note,
  DROP COLUMN fields_checked_at,
  DROP COLUMN source_slug,
  DROP COLUMN fallback_for,
  DROP COLUMN planned_state,
  DROP COLUMN geometry_type,
  DROP COLUMN design_ref;
RESET ROLE;
